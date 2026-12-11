// SPDX-License-Identifier: MIT
// Copyright (c) 2026 mugicha_xtx
#include <string.h>
#include "pico/stdlib.h"
#include "pico/multicore.h"
#include "pico/bootrom.h"
#include "hardware/clocks.h"
#include "hardware/dma.h"
#include "hardware/irq.h"
#include "hardware/pio.h"
#include "hardware/sync.h"
#include "hardware/timer.h"
#include "hardware/uart.h"
#include "tusb.h"
#include "device/dcd.h"
#include "i2s_out.pio.h"
#include "dsp_core.h"
#include "rx_usb.h"
#include "flash_cfg.h"
#include "selftest_pack.h"
#include "usb_descriptors.h"

extern const tusb_desc_device_t pack_device_descriptor;

enum {
    PIN_UART_TX    = 0,
    PIN_UART_RX    = 1,
    PIN_I2S_DATA   = 9,
    PIN_I2S_BCK    = 10,
    PIN_I2S_LRCK   = 11,
    PIN_AUDIO_MUTE = 22
};

// RP2350 endless mode UART RX ring (8 KB aligned)
volatile uint16_t uart_ring[4096] __attribute__((aligned(8192)));

// Ping-pong DMA output buffers for 32 stereo frames (Left, Right) x 32-bit I2S (256 B each)
static int32_t i2s_buf[2][DSP_I2S_BLOCK_FRAMES * 2] __attribute__((aligned(256)));
_Static_assert(sizeof(i2s_buf[0]) == 256, "Each I2S DMA ping-pong block must be 256 bytes for 8-bit hardware ring wrap");

static dsp_mixer_t mixer;
static rx_usb_audio_t mic;
static rx_parser_t parser;
static pack_profile_store_t profile_store;

static spin_lock_t *dsp_spinlock = NULL;
static volatile bool core1_ready = false;

static int uart_dma_ch = -1;
static int uart_tx_dma_ch = -1;
static int dma_i2s_a = -1;
static int dma_i2s_b = -1;
static uint pio_offset = 0;

static unsigned uart_cursor, uart_prev_write, uart_available;
static uint32_t baud, selftest_line;
static uint32_t poll_last, last_audio, last_rx_byte_us;
static uint32_t loop_last, loop_max_us, usb_isr_max_us;
static volatile uint32_t i2s_isr_max_us, i2s_deadline_misses;
static uint32_t last_servo_us;
static uint32_t uart_errors, dma_overrun, dma_faults, dma_unread_high;
static uint32_t source_drops, source_bad, source_state;
static uint32_t usb_mic_frames, usb_mic_packets, usb_zlp, usb_bad, short_writes, usb_silence;
static uint32_t pc_usb_packets, chat_usb_packets, mic_starts, spk_starts, chat_starts, bus_resets, mic_recoveries, timeout_count;
static volatile uint32_t last_mic_tx_us;

static bool tx_uart_pin_armed = false;
static bool prev_mic_stream_active = false;
static bool pending_mic_end_pkt = false;
static uint16_t s2mic_seq = 0;
static uint32_t last_s2mic_tx_us = 0;
static uint32_t last_s2mic_audio_us = 0;
static bool s2mic_pacing_active = false;
static uint32_t s2mic_audio_pkts = 0;
static uint32_t s2mic_heartbeats = 0;
static uint8_t s2mic_wire[128];

static uint32_t pio_base_div_256, pio_cur_div_256;
static float sw_lvl_lp = (float)DSP_SW_TARGET;

static uint32_t hid_page = 0;
static uint32_t boot_requested = 0;
static uint32_t flash_saves = 0;
static int16_t save_slot_requested = -1;
static bool save_store_only_requested = false;
static bool force_s2mic_hb_now = false;
static bool revert_requested = false;
static int8_t reset_mode_requested = -1;
static char save_slot_name_override[DSP_PROFILE_NAME_LEN];
static bool save_slot_has_name = false;
// Shared with USBCTRL_IRQ (tud_event_hook_cb / set_itf callbacks): must be volatile.
static volatile bool spk_active = false;
static volatile bool mic_active = false;
static volatile bool chat_active = false;
static volatile bool suspended = false;
static volatile uint8_t usb_bus_reset_req = 0; // bit0=reset pending, bit1=count bus reset
static bool timed_out = false;
static int16_t win_vol_q8[3] = {0, 0, 0};
static int16_t chat_win_vol_q8[3] = {0, 0, 0};

static dsp_eq_band_def_t staged_defs[DSP_EQ_BANDS];
static int16_t staged_preamp_db_x100 = 0;
static uint16_t staged_mask = 0;

void DSP_TIME_CRITICAL(dsp_lock_irq)(uint32_t *state_out) {
    if (dsp_spinlock) {
        *state_out = spin_lock_blocking(dsp_spinlock);
    } else {
        *state_out = save_and_disable_interrupts();
    }
}

void DSP_TIME_CRITICAL(dsp_unlock_irq)(uint32_t state) {
    if (dsp_spinlock) {
        spin_unlock(dsp_spinlock, state);
    } else {
        restore_interrupts(state);
    }
}

static uint16_t get_u16le(const uint8_t *b) {
    return (uint16_t)b[0] | ((uint16_t)b[1] << 8);
}

static int16_t get_i16le(const uint8_t *b) {
    return (int16_t)get_u16le(b);
}

static float get_f32le(const uint8_t *b) {
    float v;
    memcpy(&v, b, sizeof(v));
    return v;
}

static void put_u16le(uint8_t *b, uint16_t n) {
    b[0] = (uint8_t)n;
    b[1] = (uint8_t)(n >> 8);
}

static void put32(uint8_t *b, uint32_t n) {
    for (unsigned i = 0; i < 4u; i++) b[i] = (uint8_t)(n >> (8u * i));
}

static void put_f32le(uint8_t *b, float v) {
    memcpy(b, &v, sizeof(v));
}

static void safe_abort_dma_channel(int ch) {
    if (ch < 0) return;
    // RP2350-E5: clear EN via non-triggering alias prior to channel abort.
    hw_clear_bits(&dma_hw->ch[(uint)ch].al1_ctrl, DMA_CH0_CTRL_TRIG_EN_BITS);
    dma_channel_abort((uint)ch);
}

static void disarm_uart_tx_pin(void) {
    if (uart_tx_dma_ch >= 0) {
        safe_abort_dma_channel(uart_tx_dma_ch);
    }
    gpio_init(PIN_UART_TX);
    gpio_set_dir(PIN_UART_TX, GPIO_IN);
    gpio_pull_up(PIN_UART_TX);
    tx_uart_pin_armed = false;
    prev_mic_stream_active = false;
    pending_mic_end_pkt = false;
    s2mic_pacing_active = false;
    dsp_chat_set_uart_stream_active(&mixer, false);
}

static void configure_uart_tx_dma(void) {
    if (uart_tx_dma_ch < 0) return;
    safe_abort_dma_channel(uart_tx_dma_ch);
    dma_channel_config ctx_cfg = dma_channel_get_default_config((uint)uart_tx_dma_ch);
    channel_config_set_transfer_data_size(&ctx_cfg, DMA_SIZE_8);
    channel_config_set_read_increment(&ctx_cfg, true);
    channel_config_set_write_increment(&ctx_cfg, false);
    channel_config_set_dreq(&ctx_cfg, uart_get_dreq(uart0, true));
    dma_channel_configure((uint)uart_tx_dma_ch, &ctx_cfg, &uart_get_hw(uart0)->dr, NULL, 0, false);
}

static void arm_uart_tx_pin_if_locked(uint32_t now) {
    if (tx_uart_pin_armed || !parser.locked) return;
    configure_uart_tx_dma();
    gpio_set_function(PIN_UART_TX, GPIO_FUNC_UART);
    gpio_set_drive_strength(PIN_UART_TX, GPIO_DRIVE_STRENGTH_2MA);
    gpio_set_slew_rate(PIN_UART_TX, GPIO_SLEW_RATE_SLOW);
    tx_uart_pin_armed = true;
    // Send initial heartbeat right away so Pico1 reports rx_link_ok promptly
    last_s2mic_tx_us = now - 500000u;
}

static void uart_dma_start(void) {
    safe_abort_dma_channel(uart_dma_ch);
    // Drain only after the RX DMA is stopped so it cannot race the CPU for UART0->DR.
    while (uart_is_readable(uart0)) (void)uart_get_hw(uart0)->dr;
    uart_get_hw(uart0)->rsr = 0;
    dma_channel_config c = dma_channel_get_default_config((uint)uart_dma_ch);
    channel_config_set_transfer_data_size(&c, DMA_SIZE_16);
    channel_config_set_read_increment(&c, false);
    channel_config_set_write_increment(&c, true);
    channel_config_set_ring(&c, true, 13);
    channel_config_set_dreq(&c, uart_get_dreq(uart0, false));
    dma_channel_configure((uint)uart_dma_ch, &c, uart_ring, &uart_get_hw(uart0)->dr,
                          dma_encode_endless_transfer_count(), true);
    uart_cursor = 0;
    uart_prev_write = 0;
    uart_available = 0;
    poll_last = time_us_32();
}

static void uart_rx_setup(void) {
    disarm_uart_tx_pin();
    gpio_pull_up(PIN_UART_RX);
    gpio_set_function(PIN_UART_RX, GPIO_FUNC_UART);
    while (uart_is_readable(uart0)) (void)uart_get_hw(uart0)->dr;
    uart_get_hw(uart0)->rsr = 0;
    rx_parser_reset(&parser);
    source_state = 0;
    rx_usb_flush(&mic);
    dsp_sw_flush(&mixer);
    uart_dma_start();
}

// Re-synchronize RX UART ring after a Flash erase/program stall without dropping GP0 TX.
// The link-lock flag is kept (1.2 s silence timeout still disarms) so an in-call mic stream is not cut.
static void uart_rx_resync_after_flash(void) {
    parser.used = 0;
    rx_usb_flush(&mic);
    dsp_sw_flush(&mixer);
    uart_dma_start();
}

// =============================================================================
// Core 1 Dedicated SRAM Audio Engine (never accesses XIP Flash)
// =============================================================================
static void __isr DSP_TIME_CRITICAL(i2s_dma_irq0_handler)(void) {
    uint32_t start = timer_hw->timerawl;
    const uint32_t mask_a = 1u << (unsigned)dma_i2s_a;
    const uint32_t mask_b = 1u << (unsigned)dma_i2s_b;
    uint32_t status = dma_hw->ints0 & (mask_a | mask_b);

    if (status == (mask_a | mask_b)) {
        // Only clear the inactive ping-pong half so we never overwrite samples DMA is actively reading,
        // and write via volatile pointer so the compiler never emits a call to Flash-resident memset().
        unsigned idle_idx = dma_channel_is_busy((uint)dma_i2s_a) ? 1u : 0u;
        volatile int32_t *dst = i2s_buf[idle_idx];
        for (unsigned k = 0; k < DSP_I2S_BLOCK_FRAMES * 2u; k++) {
            dst[k] = 0;
        }
        dma_hw->ints0 = mask_a | mask_b;
        i2s_deadline_misses++;
    } else {
        if (status & mask_a) {
            dma_hw->ints0 = mask_a;
            dsp_render_i2s_block(&mixer, i2s_buf[0], DSP_I2S_BLOCK_FRAMES);
        }
        if (status & mask_b) {
            dma_hw->ints0 = mask_b;
            dsp_render_i2s_block(&mixer, i2s_buf[1], DSP_I2S_BLOCK_FRAMES);
        }
    }

    uint32_t elapsed = timer_hw->timerawl - start;
    if (elapsed > i2s_isr_max_us) i2s_isr_max_us = elapsed;
}

void DSP_TIME_CRITICAL(core1_entry)(void) {
    irq_set_exclusive_handler(DMA_IRQ_0, i2s_dma_irq0_handler);
    irq_set_priority(DMA_IRQ_0, 0x40);
    dma_hw->ints0 = (1u << (unsigned)dma_i2s_a) | (1u << (unsigned)dma_i2s_b);
    dma_channel_set_irq0_enabled((uint)dma_i2s_a, true);
    dma_channel_set_irq0_enabled((uint)dma_i2s_b, true);
    irq_set_enabled(DMA_IRQ_0, true);

    pio_sm_set_enabled(pio0, 0, true);
    dma_channel_start((uint)dma_i2s_a);

    __dmb();
    core1_ready = true;

    while (true) {
        __wfi();
    }
}

static void i2s_prepare_channels(void) {
    memset(i2s_buf, 0, sizeof(i2s_buf));

    pio_sm_set_enabled(pio0, 0, false);
    pio_sm_clear_fifos(pio0, 0);

    pio_sm_config smc = i2s_out_32_program_get_default_config(pio_offset);
    sm_config_set_out_pins(&smc, PIN_I2S_DATA, 1);
    sm_config_set_sideset_pins(&smc, PIN_I2S_BCK);
    sm_config_set_out_shift(&smc, false, true, 32);
    sm_config_set_fifo_join(&smc, PIO_FIFO_JOIN_TX);
    sm_config_set_clkdiv_int_frac8(&smc, pio_cur_div_256 >> 8, (uint8_t)(pio_cur_div_256 & 0xffu));

    pio_sm_init(pio0, 0, pio_offset + i2s_out_32_offset_entry_point, &smc);

    dma_channel_config ca = dma_channel_get_default_config((uint)dma_i2s_a);
    channel_config_set_transfer_data_size(&ca, DMA_SIZE_32);
    channel_config_set_read_increment(&ca, true);
    channel_config_set_write_increment(&ca, false);
    channel_config_set_ring(&ca, false, 8);
    channel_config_set_dreq(&ca, pio_get_dreq(pio0, 0, true));
    channel_config_set_chain_to(&ca, (uint)dma_i2s_b);
    dma_channel_configure((uint)dma_i2s_a, &ca, &pio0->txf[0], i2s_buf[0],
                          dma_encode_transfer_count(DSP_I2S_BLOCK_FRAMES * 2u), false);

    dma_channel_config cb = dma_channel_get_default_config((uint)dma_i2s_b);
    channel_config_set_transfer_data_size(&cb, DMA_SIZE_32);
    channel_config_set_read_increment(&cb, true);
    channel_config_set_write_increment(&cb, false);
    channel_config_set_ring(&cb, false, 8);
    channel_config_set_dreq(&cb, pio_get_dreq(pio0, 0, true));
    channel_config_set_chain_to(&cb, (uint)dma_i2s_a);
    dma_channel_configure((uint)dma_i2s_b, &cb, &pio0->txf[0], i2s_buf[1],
                          dma_encode_transfer_count(DSP_I2S_BLOCK_FRAMES * 2u), false);
}

static void on_uart_packet(const rx_packet_t *p, void *ctx) {
    (void)ctx;
    uint32_t now = time_us_32();
    last_rx_byte_us = now;
    if (p->type == 2) {
        source_drops = p->drops;
        source_bad = p->bad;
        source_state = get_u16le(p->pcm + 16) | ((uint32_t)get_u16le(p->pcm + 18) << 16);
    }
    if (p->type == 1) {
        last_audio = now;
        timed_out = false;
    }

    rx_route_packet(&mic, &mixer, p);

    if (p->type == 2 && (p->flags & 8u) && p->session == mic.session) {
        timed_out = true;
    }
}

static void uart_poll(void) {
    uint32_t poll_now = time_us_32();
    // 4096-entry UART RX ring wraps in ~13.6 ms at full 3 Mbps wire rate; enforce 10 ms ceiling
    if ((uint32_t)(poll_now - poll_last) > 10000u) {
        dma_overrun++;
        rx_parser_reset(&parser);
        source_state = 0;
        rx_usb_flush(&mic);
        dsp_sw_flush(&mixer);
        uart_dma_start();
        return;
    }
    poll_last = poll_now;
    if (!dma_channel_is_busy((uint)uart_dma_ch)) {
        dma_faults++;
        rx_parser_reset(&parser);
        source_state = 0;
        rx_usb_flush(&mic);
        dsp_sw_flush(&mixer);
        uart_dma_start();
        return;
    }

    unsigned write = (unsigned)(((uintptr_t)dma_channel_hw_addr((uint)uart_dma_ch)->write_addr - (uintptr_t)uart_ring) / 2u);
    write &= 4095u;
    uart_available += (write - uart_prev_write) & 4095u;
    uart_prev_write = write;
    if (uart_available > dma_unread_high) dma_unread_high = uart_available;
    if (uart_available > 4096u - 512u) {
        dma_overrun++;
        rx_parser_reset(&parser);
        source_state = 0;
        rx_usb_flush(&mic);
        dsp_sw_flush(&mixer);
        uart_dma_start();
        return;
    }

    unsigned count = uart_available;
    if (count > 256u) count = 256u;
    uint16_t scratch[256];
    for (unsigned i = 0; i < count; i++) scratch[i] = uart_ring[(uart_cursor + i) & 4095u];
    uart_cursor = (uart_cursor + count) & 4095u;
    uart_available -= count;

    for (unsigned i = 0; i < count; i++) {
        if (scratch[i] & 0xf00u) {
            uart_errors++;
            uart_get_hw(uart0)->rsr = 0;
            rx_parser_reset(&parser);
            source_state = 0;
            rx_usb_flush(&mic);
            dsp_sw_flush(&mixer);
            continue;
        }
        uint8_t byte = (uint8_t)scratch[i];
        rx_feed(&parser, &byte, 1u, on_uart_packet, NULL);
    }

    uint32_t post_rx_now = time_us_32();
    if (parser.locked) {
        arm_uart_tx_pin_if_locked(post_rx_now);
    }
    if ((parser.locked || tx_uart_pin_armed) && (uint32_t)(post_rx_now - last_rx_byte_us) > 1200000u) {
        rx_parser_reset(&parser);
        source_state = 0;
        disarm_uart_tx_pin();
        last_rx_byte_us = post_rx_now;
    }

    if (last_audio && !timed_out && (uint32_t)(post_rx_now - last_audio) > 100000u) {
        uint32_t irq = 0;
        dsp_lock_irq(&irq);
        rx_usb_mark_ended(&mic);
        mixer.sw_ended = true;
        dsp_unlock_irq(irq);
        timed_out = true;
        timeout_count++;
    }
}

// Reverse UART transmitter (Pico2 GP0 TX -> Pico1 GP1 RX):
// - Zero 1ms audio packets when idle!
// - Sends 1ms S2MIC001 audio packets ONLY when PC Chat Out is active, unmuted, AND Switch 2 opened Mic alt=1.
// - Otherwise sends only a tiny 20-byte heartbeat once every 500 ms.
#define S2MIC_FLAG_USB_ENABLE 0x0010u
#define S2MIC_FLAG_CFG_VALID  0x0020u

static bool win_mask_all_muted(uint8_t mask) {
    return (mask & 1u) != 0u || (mask & 6u) == 6u;
}

// Effective Windows volume shown in diagnostics: master + louder of L/R, in centi-dB.
static int16_t win_eff_vol_db_x100(const int32_t v[3]) {
    int32_t side = v[1] > v[2] ? v[1] : v[2];
    int32_t db = v[0] + side;
    if (db < -6000) db = -6000;
    if (db > 0) db = 0;
    return (int16_t)db;
}

static void reverse_uart_poll(uint32_t now) {
    if (!tx_uart_pin_armed || uart_tx_dma_ch < 0) return;

    uint16_t cfg_flags = S2MIC_FLAG_CFG_VALID | (profile_store.mic_send_enabled ? S2MIC_FLAG_USB_ENABLE : 0u);
    bool tx_mic_host_active = parser.locked && ((source_state & 0x0200u) != 0u);
    bool user_mic_unmuted = ((mixer.params.user_mute_mask & DSP_MUTE_MIC_SEND) == 0u) &&
                            !win_mask_all_muted(mixer.params.chat_win_mute_mask);
    bool want_stream = profile_store.mic_send_enabled && chat_active && !suspended && user_mic_unmuted && tx_mic_host_active;

    if (prev_mic_stream_active && !want_stream) {
        pending_mic_end_pkt = true;
    }
    if (!want_stream) s2mic_pacing_active = false;
    prev_mic_stream_active = want_stream;
    dsp_chat_set_uart_stream_active(&mixer, want_stream);

    if (dma_channel_is_busy((uint)uart_tx_dma_ch)) return;

    if (pending_mic_end_pkt) {
        pending_mic_end_pkt = false;
        unsigned len = dsp_s2mic_encode(s2mic_wire, 2u, (uint16_t)(2u | cfg_flags), s2mic_seq++, NULL, 0u);
        dma_channel_set_read_addr((uint)uart_tx_dma_ch, s2mic_wire, false);
        dma_channel_set_trans_count((uint)uart_tx_dma_ch, len, true);
        s2mic_heartbeats++;
        last_s2mic_tx_us = now;
        return;
    }

    if (want_stream) {
        // USB OUT delivers 48 frames every 1 ms; pace packets at 1 ms so the ring keeps a 47/48/49 cushion
        // instead of being drained into 48/47/1-sample bursts.
        bool due = !s2mic_pacing_active || (uint32_t)(now - last_s2mic_audio_us) >= 1000u;
        if (due) {
            uint8_t mono_pcm[DSP_S2MIC_MAX_PCM];
            unsigned pcm_bytes = dsp_chat_pop_mono_packet(&mixer, mono_pcm);
            if (pcm_bytes > 0u) {
                unsigned len = dsp_s2mic_encode(s2mic_wire, 1u, (uint16_t)(1u | cfg_flags), s2mic_seq++, mono_pcm, (uint16_t)pcm_bytes);
                dma_channel_set_read_addr((uint)uart_tx_dma_ch, s2mic_wire, false);
                dma_channel_set_trans_count((uint)uart_tx_dma_ch, len, true);
                s2mic_audio_pkts++;
                last_s2mic_tx_us = now;
                if (!s2mic_pacing_active || (uint32_t)(now - last_s2mic_audio_us) >= 2000u) last_s2mic_audio_us = now;
                else last_s2mic_audio_us += 1000u;
                s2mic_pacing_active = true;
                return;
            }
            s2mic_pacing_active = false;
        }
    }

    // Minimal 500 ms keepalive heartbeat (or immediate notification on toggle)
    if (force_s2mic_hb_now || (uint32_t)(now - last_s2mic_tx_us) >= 500000u) {
        force_s2mic_hb_now = false;
        unsigned len = dsp_s2mic_encode(s2mic_wire, 2u, cfg_flags, s2mic_seq++, NULL, 0u);
        dma_channel_set_read_addr((uint)uart_tx_dma_ch, s2mic_wire, false);
        dma_channel_set_trans_count((uint)uart_tx_dma_ch, len, true);
        s2mic_heartbeats++;
        last_s2mic_tx_us = now;
    }
}

static void pio_clock_servo_poll(uint32_t now) {
    if ((uint32_t)(now - last_servo_us) < 10000u) return;
    last_servo_us = now;

    int32_t delta = 0;
    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    bool sw_primed_now = mixer.sw_primed;
    uint32_t sw_lvl_now = dsp_sw_level(&mixer);
    dsp_unlock_irq(irq);
    if (sw_primed_now) {
        uint32_t lvl = sw_lvl_now;
        sw_lvl_lp += 0.10f * ((float)lvl - sw_lvl_lp);
        float err = sw_lvl_lp - (float)DSP_SW_TARGET;
        if (err > 12.0f) {
            int32_t steps = 1 + (int32_t)((err - 12.0f) * (1.0f / 12.0f));
            delta = -(steps > 6 ? 6 : steps);
        } else if (err < -12.0f) {
            int32_t steps = 1 + (int32_t)((-err - 12.0f) * (1.0f / 12.0f));
            delta = (steps > 6 ? 6 : steps);
        }
    } else {
        sw_lvl_lp = (float)DSP_SW_TARGET;
    }

    uint32_t target_div = (uint32_t)((int32_t)pio_base_div_256 + delta);
    if (target_div != pio_cur_div_256) {
        pio_cur_div_256 = target_div;
        pio_sm_set_clkdiv_int_frac8(pio0, 0, target_div >> 8, (uint8_t)(target_div & 0xffu));
    }
}

static void fill_mic(void) {
    uint8_t pcm[196];
    unsigned real = 0;
    unsigned n = rx_usb_packet(&mic, pcm, &real);
    usb_silence += n - real;
    unsigned wrote = tud_audio_n_write(0, pcm, (uint16_t)(n * 4u));
    if (wrote != n * 4u) {
        short_writes++;
        tud_audio_n_clear_ep_in_ff(0);
        rx_usb_flush(&mic);
    }
}

bool tud_audio_rx_done_isr(uint8_t port, uint16_t n_bytes, uint8_t func_id, uint8_t ep, uint8_t alt) {
    (void)port; (void)n_bytes; (void)ep; (void)alt;
    uint32_t start = time_us_32();
    uint8_t buf[196];
    if (func_id == 0u) {
        uint16_t avail = tud_audio_n_available(0);
        while (avail >= 4u) {
            uint16_t want = (uint16_t)(avail & ~3u);
            if (want > sizeof(buf)) want = sizeof(buf);
            uint16_t got = tud_audio_n_read(0, buf, want);
            unsigned frames = got / 4u;
            if (frames && spk_active && !suspended) {
                dsp_pc_push_s16le(&mixer, buf, frames);
                pc_usb_packets++;
            }
            avail = tud_audio_n_available(0);
        }
        if (avail > 0u) tud_audio_n_clear_ep_out_ff(0);
    } else if (func_id == 1u) {
        uint16_t avail = tud_audio_n_available(1);
        while (avail >= 4u) {
            uint16_t want = (uint16_t)(avail & ~3u);
            if (want > sizeof(buf)) want = sizeof(buf);
            uint16_t got = tud_audio_n_read(1, buf, want);
            unsigned frames = got / 4u;
            if (frames && chat_active && !suspended && profile_store.mic_send_enabled) {
                dsp_chat_push_s16le(&mixer, buf, frames);
                chat_usb_packets++;
            }
            avail = tud_audio_n_available(1);
        }
        if (avail > 0u) tud_audio_n_clear_ep_out_ff(1);
    }
    uint32_t elapsed = time_us_32() - start;
    if (elapsed > usb_isr_max_us) usb_isr_max_us = elapsed;
    return true;
}

bool tud_audio_tx_done_isr(uint8_t port, uint16_t n, uint8_t func_id, uint8_t ep, uint8_t alt) {
    (void)port; (void)ep; (void)alt;
    if (func_id != 0u) return true;
    uint32_t start = time_us_32();
    last_mic_tx_us = start;
    if (mic_active && !suspended) {
        if (!n) usb_zlp++;
        else if ((n % 4u) || n < 188u || n > 196u) usb_bad++;
        else {
            usb_mic_packets++;
            usb_mic_frames += n / 4u;
        }
        fill_mic();
    }
    uint32_t elapsed = time_us_32() - start;
    if (elapsed > usb_isr_max_us) usb_isr_max_us = elapsed;
    return true;
}

bool tud_audio_set_itf_cb(uint8_t port, const tusb_control_request_t *r) {
    (void)port;
    uint8_t itf = TU_U16_LOW(r->wIndex);
    uint8_t alt = TU_U16_LOW(r->wValue);
    if (alt > 1u) return false;

    if (itf == ITF_NUM_AUDIO_STREAMING_SPK) {
        uint32_t irq = save_and_disable_interrupts();
        suspended = false;
        spk_active = (alt == 1u);
        tud_audio_n_clear_ep_out_ff(0);
        restore_interrupts(irq);
        dsp_pc_set_active(&mixer, spk_active);
        if (spk_active) spk_starts++;
        return true;
    }
    if (itf == ITF_NUM_AUDIO_STREAMING_MIC) {
        uint32_t irq = save_and_disable_interrupts();
        suspended = false;
        mic_active = (alt == 1u);
        rx_usb_set_active(&mic, mic_active);
        if (mic_active) {
            mic_starts++;
            last_mic_tx_us = time_us_32();
            tud_audio_n_clear_ep_in_ff(0);
            tu_fifo_set_overwritable(tud_audio_n_get_ep_in_ff(0), false);
            fill_mic();
        }
        restore_interrupts(irq);
        return true;
    }
    if (itf == ITF_NUM_CHAT_STREAMING_OUT) {
        uint32_t irq = save_and_disable_interrupts();
        suspended = false;
        chat_active = (alt == 1u);
        tud_audio_n_clear_ep_out_ff(1);
        restore_interrupts(irq);
        dsp_chat_set_usb_active(&mixer, chat_active);
        if (chat_active) chat_starts++;
        return true;
    }
    return false;
}

bool tud_audio_set_itf_close_ep_cb(uint8_t port, const tusb_control_request_t *r) {
    (void)port;
    uint8_t itf = TU_U16_LOW(r->wIndex);
    if (itf == ITF_NUM_AUDIO_STREAMING_SPK) {
        spk_active = false;
        dsp_pc_set_active(&mixer, false);
    } else if (itf == ITF_NUM_AUDIO_STREAMING_MIC) {
        uint32_t irq = save_and_disable_interrupts();
        mic_active = false;
        rx_usb_set_active(&mic, false);
        restore_interrupts(irq);
    } else if (itf == ITF_NUM_CHAT_STREAMING_OUT) {
        chat_active = false;
        dsp_chat_set_usb_active(&mixer, false);
    }
    return true;
}

void tud_mount_cb(void) {
    suspended = false;
}

static void reset_usb_host_state(bool count_bus_reset) {
    spk_active = false;
    mic_active = false;
    chat_active = false;
    suspended = false;
    staged_mask = 0;
    for (uint8_t ch = 0; ch <= 2u; ch++) {
        win_vol_q8[ch] = 0;
        chat_win_vol_q8[ch] = 0;
        dsp_mixer_set_win_vol_q8(&mixer, ch, 0);
        dsp_mixer_set_win_mute(&mixer, ch, false);
        dsp_mixer_set_chat_win_vol_q8(&mixer, ch, 0);
        dsp_mixer_set_chat_win_mute(&mixer, ch, false);
        rx_usb_set_vol_q8(&mic, ch, 0);
        rx_usb_set_mute(&mic, ch, false);
    }
    dsp_pc_set_active(&mixer, false);
    dsp_chat_set_usb_active(&mixer, false);
    rx_usb_set_active(&mic, false);
    if (count_bus_reset) bus_resets++;
}

void tud_event_hook_cb(uint8_t port, uint32_t event, bool isr) {
    (void)port; (void)isr;
    if (event == DCD_EVENT_BUS_RESET_START || event == DCD_EVENT_BUS_RESET_END) {
        spk_active = false;
        mic_active = false;
        chat_active = false;
        usb_bus_reset_req |= (uint8_t)(1u | (event == DCD_EVENT_BUS_RESET_END ? 2u : 0u));
    }
}

void tud_umount_cb(void) {
    reset_usb_host_state(false);
}

void tud_suspend_cb(bool remote) {
    (void)remote;
    suspended = true;
    dsp_pc_set_active(&mixer, false);
    dsp_chat_set_usb_active(&mixer, false);
    rx_usb_set_active(&mic, false);
}

void tud_resume_cb(void) {
    suspended = false;
    dsp_pc_set_active(&mixer, spk_active);
    dsp_chat_set_usb_active(&mixer, chat_active);
    uint32_t irq = save_and_disable_interrupts();
    rx_usb_set_active(&mic, mic_active);
    if (mic_active) {
        last_mic_tx_us = time_us_32();
        tud_audio_n_clear_ep_in_ff(0);
        fill_mic();
    }
    restore_interrupts(irq);
}

bool tud_audio_get_req_entity_cb(uint8_t port, const tusb_control_request_t *r) {
    uint8_t entity_id = TU_U16_HIGH(r->wIndex);
    uint8_t ctrl_sel = TU_U16_HIGH(r->wValue);
    uint8_t ch = TU_U16_LOW(r->wValue);

    if (entity_id == UAC2_ENTITY_SPK_CLOCK ||
        entity_id == UAC2_ENTITY_MIC_CLOCK ||
        entity_id == UAC2_ENTITY_CHAT_CLOCK) {
        if (ctrl_sel == AUDIO20_CS_CTRL_SAM_FREQ && r->bRequest == AUDIO20_CS_REQ_CUR) {
            audio20_control_cur_4_t curf = { .bCur = 48000 };
            return tud_audio_buffer_and_schedule_control_xfer(port, r, &curf, sizeof(curf));
        }
        if (ctrl_sel == AUDIO20_CS_CTRL_SAM_FREQ && r->bRequest == AUDIO20_CS_REQ_RANGE) {
            audio20_control_range_4_n_t(1) rangef = {
                .wNumSubRanges = 1,
                .subrange[0] = { .bMin = 48000, .bMax = 48000, .bRes = 0 }
            };
            return tud_audio_buffer_and_schedule_control_xfer(port, r, &rangef, sizeof(rangef));
        }
        if (ctrl_sel == AUDIO20_CS_CTRL_CLK_VALID && r->bRequest == AUDIO20_CS_REQ_CUR) {
            audio20_control_cur_1_t valid = { .bCur = 1 };
            return tud_audio_buffer_and_schedule_control_xfer(port, r, &valid, sizeof(valid));
        }
        return false;
    }

    if (entity_id == UAC2_ENTITY_SPK_FEATURE_UNIT ||
        entity_id == UAC2_ENTITY_MIC_FEATURE_UNIT ||
        entity_id == UAC2_ENTITY_CHAT_FEATURE_UNIT) {
        TU_VERIFY(ch <= 2u);
        if (ctrl_sel == AUDIO20_FU_CTRL_MUTE && r->bRequest == AUDIO20_CS_REQ_CUR) {
            uint8_t mask = (entity_id == UAC2_ENTITY_MIC_FEATURE_UNIT) ? mic.mute_mask :
                           (entity_id == UAC2_ENTITY_CHAT_FEATURE_UNIT) ? mixer.params.chat_win_mute_mask :
                                                                          mixer.params.win_mute_mask;
            audio20_control_cur_1_t m = { .bCur = (int8_t)((mask >> ch) & 1u) };
            return tud_audio_buffer_and_schedule_control_xfer(port, r, &m, sizeof(m));
        }
        if (ctrl_sel == AUDIO20_FU_CTRL_VOLUME) {
            if (r->bRequest == AUDIO20_CS_REQ_RANGE) {
                audio20_control_range_2_n_t(1) rv = {
                    .wNumSubRanges = 1,
                    .subrange[0] = { .bMin = DSP_WIN_VOL_Q8_MIN, .bMax = DSP_WIN_VOL_Q8_MAX, .bRes = 128 }
                };
                return tud_audio_buffer_and_schedule_control_xfer(port, r, &rv, sizeof(rv));
            }
            if (r->bRequest == AUDIO20_CS_REQ_CUR) {
                int16_t cur_q8 = (entity_id == UAC2_ENTITY_MIC_FEATURE_UNIT) ? mic.vol_q8[ch] :
                                 (entity_id == UAC2_ENTITY_CHAT_FEATURE_UNIT) ? chat_win_vol_q8[ch] :
                                                                                win_vol_q8[ch];
                audio20_control_cur_2_t cv = { .bCur = cur_q8 };
                return tud_audio_buffer_and_schedule_control_xfer(port, r, &cv, sizeof(cv));
            }
        }
    }
    return false;
}

bool tud_audio_set_req_entity_cb(uint8_t port, const tusb_control_request_t *r, uint8_t *buf) {
    (void)port;
    uint8_t entity_id = TU_U16_HIGH(r->wIndex);
    uint8_t ctrl_sel = TU_U16_HIGH(r->wValue);
    uint8_t ch = TU_U16_LOW(r->wValue);

    if (entity_id == UAC2_ENTITY_SPK_CLOCK ||
        entity_id == UAC2_ENTITY_MIC_CLOCK ||
        entity_id == UAC2_ENTITY_CHAT_CLOCK) {
        if (ctrl_sel == AUDIO20_CS_CTRL_SAM_FREQ && r->bRequest == AUDIO20_CS_REQ_CUR && r->wLength == 4u) {
            uint32_t rate = (uint32_t)((const audio20_control_cur_4_t *)buf)->bCur;
            return rate == 48000u;
        }
        return false;
    }

    if (entity_id == UAC2_ENTITY_SPK_FEATURE_UNIT ||
        entity_id == UAC2_ENTITY_MIC_FEATURE_UNIT ||
        entity_id == UAC2_ENTITY_CHAT_FEATURE_UNIT) {
        TU_VERIFY(ch <= 2u && r->bRequest == AUDIO20_CS_REQ_CUR);
        if (ctrl_sel == AUDIO20_FU_CTRL_MUTE) {
            TU_VERIFY(r->wLength == 1u);
            bool muted = (buf[0] != 0u);
            if (entity_id == UAC2_ENTITY_MIC_FEATURE_UNIT) rx_usb_set_mute(&mic, ch, muted);
            else if (entity_id == UAC2_ENTITY_CHAT_FEATURE_UNIT) dsp_mixer_set_chat_win_mute(&mixer, ch, muted);
            else dsp_mixer_set_win_mute(&mixer, ch, muted);
            return true;
        }
        if (ctrl_sel == AUDIO20_FU_CTRL_VOLUME) {
            TU_VERIFY(r->wLength == 2u);
            int16_t vq8 = ((const audio20_control_cur_2_t *)buf)->bCur;
            if (vq8 < DSP_WIN_VOL_Q8_MIN) vq8 = DSP_WIN_VOL_Q8_MIN;
            if (vq8 > DSP_WIN_VOL_Q8_MAX) vq8 = DSP_WIN_VOL_Q8_MAX;
            if (entity_id == UAC2_ENTITY_MIC_FEATURE_UNIT) {
                rx_usb_set_vol_q8(&mic, ch, vq8);
            } else if (entity_id == UAC2_ENTITY_CHAT_FEATURE_UNIT) {
                chat_win_vol_q8[ch] = vq8;
                dsp_mixer_set_chat_win_vol_q8(&mixer, ch, vq8);
            } else {
                win_vol_q8[ch] = vq8;
                dsp_mixer_set_win_vol_q8(&mixer, ch, vq8);
            }
            return true;
        }
    }
    return false;
}

static void encode_band_12b(uint8_t out[12], const dsp_eq_band_def_t *d) {
    int32_t g_x100 = (int32_t)(d->gain_db >= 0.0f ? (d->gain_db * 100.0f + 0.5f) : (d->gain_db * 100.0f - 0.5f));
    if (g_x100 < DSP_EQ_GAIN_DB_MIN_X100) g_x100 = DSP_EQ_GAIN_DB_MIN_X100;
    if (g_x100 > DSP_EQ_GAIN_DB_MAX_X100) g_x100 = DSP_EQ_GAIN_DB_MAX_X100;
    out[0] = d->type;
    out[1] = d->enabled ? 1u : 0u;
    put_u16le(out + 2, (uint16_t)(int16_t)g_x100);
    put_f32le(out + 4, d->fc_hz);
    put_f32le(out + 8, d->q);
}

static bool decode_band_12b(const uint8_t in[12], dsp_eq_band_def_t *out_d) {
    dsp_eq_band_def_t d = {
        .type = in[0],
        .enabled = in[1] ? 1u : 0u,
        .reserved = 0u,
        .fc_hz = get_f32le(in + 4),
        .gain_db = (float)get_i16le(in + 2) * 0.01f,
        .q = get_f32le(in + 8)
    };
    if (!dsp_eq_band_def_sanitize(&d)) return false;
    *out_d = d;
    return true;
}

// =============================================================================
// UAP2 Vendor HID Protocol (WebHID + PowerShell CLI)
// =============================================================================
uint16_t tud_hid_get_report_cb(uint8_t itf, uint8_t id, hid_report_type_t type, uint8_t *out, uint16_t len) {
    (void)itf;
    if (id || (type != HID_REPORT_TYPE_FEATURE && type != HID_REPORT_TYPE_INPUT)) return 0;

    uint8_t b[63] = {0};
    memcpy(b, "UAP2", 4);
    b[4] = 2u;
    b[5] = (uint8_t)hid_page;

    bool tx_rx_ok = parser.locked && ((source_state & 0x0100u) != 0u);
    bool tx_mic_on = parser.locked && ((source_state & 0x0200u) != 0u);
    bool dirty = flash_cfg_is_dirty(&profile_store, &mixer);

    b[6] = (uint8_t)((mic_active ? 1u : 0u) |
                     (spk_active ? 2u : 0u) |
                     (chat_active ? 4u : 0u) |
                     (parser.locked ? 8u : 0u) |
                     (tx_rx_ok ? 16u : 0u) |
                     (tx_mic_on ? 32u : 0u) |
                     (profile_store.flash_loaded ? 64u : 0u) |
                     (dirty ? 128u : 0u));
    b[7] = (uint8_t)((profile_store.active_slot & 0x07u) |
                     (mixer.test_tone_enabled ? 64u : 0u) |
                     (mixer.params.eq_enabled ? 128u : 0u));
    put_u16le(b + 60, pack_device_descriptor.bcdDevice);
    b[62] = (uint8_t)((mixer.params.eq_target & 1u) |
                      ((profile_store.mic_send_enabled ? 1u : 0u) << 1) |
                      ((mixer.params.user_mute_mask & DSP_MUTE_ALL_MASK) << 2));

    if (hid_page == 0u) {
        dsp_meters_t mtr;
        dsp_mixer_read_and_clear_meters(&mixer, &mtr);
        uint32_t irq = 0;
        dsp_lock_irq(&irq);
        int16_t master_db = (int16_t)mixer.params.master_db_x100;
        int16_t game_db   = (int16_t)mixer.params.game_db_x100;
        int16_t pc_db     = (int16_t)mixer.params.pc_trim_db_x100;
        int16_t mic_db    = (int16_t)mixer.params.mic_send_db_x100;
        int16_t pre_db    = mixer.eq.preamp_db_x100;
        int16_t wspk_db   = win_eff_vol_db_x100(mixer.params.win_vol_db_x100);
        int16_t wchat_db  = win_eff_vol_db_x100(mixer.params.chat_win_vol_db_x100);
        uint8_t wmute = (uint8_t)((win_mask_all_muted(mixer.params.win_mute_mask) ? 1u : 0u) |
                                  (win_mask_all_muted(mic.mute_mask) ? 2u : 0u) |
                                  (win_mask_all_muted(mixer.params.chat_win_mute_mask) ? 4u : 0u));
        uint32_t clips = mixer.clip_count;
        dsp_unlock_irq(irq);

        uint16_t tx_ver = parser.locked ? (uint16_t)(source_state >> 16) : 0u;
        uint16_t tx_st  = parser.locked ? (uint16_t)(source_state & 0xffffu) : 0u;

        put_u16le(b + 8,  (uint16_t)master_db);
        put_u16le(b + 10, 0u);
        put_u16le(b + 12, (uint16_t)game_db);
        put_u16le(b + 14, (uint16_t)pc_db);
        put_u16le(b + 16, (uint16_t)mic_db);
        put_u16le(b + 18, (uint16_t)pre_db);
        put_u16le(b + 20, (uint16_t)wspk_db);
        put_u16le(b + 22, (uint16_t)wchat_db);
        b[24] = wmute;
        b[25] = (uint8_t)((1u << DSP_PROFILE_SLOTS) - 1u);
        put_u16le(b + 26, tx_ver);
        put_u16le(b + 28, mtr.sw_l);
        put_u16le(b + 30, mtr.sw_r);
        put_u16le(b + 32, mtr.pc_l);
        put_u16le(b + 34, mtr.pc_r);
        put_u16le(b + 36, mtr.chat_in);
        put_u16le(b + 38, mtr.out_l);
        put_u16le(b + 40, mtr.out_r);
        put_u16le(b + 42, tx_st);
        put32(b + 44, clips);
        put32(b + 48, flash_saves);
        put32(b + 52, parser.crc + parser.bad + uart_errors);
        put32(b + 56, selftest_line);
    } else if (hid_page == 1u) {
        memcpy(b + 8, profile_store.live_name, DSP_PROFILE_NAME_LEN);
        uint32_t irq1 = 0;
        dsp_lock_irq(&irq1);
        uint32_t sw_lvl = dsp_sw_level(&mixer);
        uint32_t pc_lvl = dsp_pc_level(&mixer);
        uint32_t mic_lvl = rx_usb_level(&mic);
        dsp_unlock_irq(irq1);
        put32(b + 40, sw_lvl);
        put32(b + 44, pc_lvl);
        put32(b + 48, mic_lvl);
        put32(b + 52, i2s_isr_max_us);
        put32(b + 56, loop_max_us);
    } else if (hid_page >= 2u && hid_page < 2u + DSP_PROFILE_SLOTS) {
        unsigned slot = hid_page - 2u;
        const pack_profile_t *p = &profile_store.slots[slot];
        b[8] = (uint8_t)slot;
        b[9] = (uint8_t)((p->eq_enabled ? 1u : 0u) |
                         ((p->eq_target & 1u) << 1));
        put_u16le(b + 10, (uint16_t)p->master_db_x100);
        put_u16le(b + 12, (uint16_t)p->game_db_x100);
        put_u16le(b + 14, (uint16_t)p->pc_trim_db_x100);
        put_u16le(b + 16, (uint16_t)p->mic_send_db_x100);
        put_u16le(b + 18, (uint16_t)p->preamp_db_x100);
        memcpy(b + 24, p->name, DSP_PROFILE_NAME_LEN);
        put32(b + 56, p->crc32);
    } else if (hid_page >= 8u && hid_page <= 10u) {
        dsp_eq_band_def_t defs_copy[DSP_EQ_BANDS];
        int16_t pre_db = 0;
        uint32_t irq = 0;
        dsp_lock_irq(&irq);
        pre_db = mixer.eq.preamp_db_x100;
        memcpy(defs_copy, mixer.eq.defs, sizeof(defs_copy));
        dsp_unlock_irq(irq);

        unsigned start_b = (hid_page - 8u) * 4u;
        unsigned count_b = (hid_page == 10u) ? 3u : 4u;
        for (unsigned k = 0; k < count_b; k++) {
            encode_band_12b(b + 8u + k * 12u, &defs_copy[start_b + k]);
        }
        if (hid_page == 8u) {
            put32(b + 56, (uint32_t)(int32_t)pre_db);
        } else if (hid_page == 10u) {
            uint8_t crc_buf[2 + DSP_EQ_BANDS * 12];
            put_u16le(crc_buf, (uint16_t)pre_db);
            for (unsigned i = 0; i < DSP_EQ_BANDS; i++) {
                encode_band_12b(crc_buf + 2u + i * 12u, &defs_copy[i]);
            }
            put32(b + 56, dsp_crc32(crc_buf, sizeof(crc_buf)));
        }
    } else if (hid_page == 11u) {
        uint32_t irq11 = 0;
        dsp_lock_irq(&irq11);
        uint32_t mic_received = mic.received;
        uint32_t mic_underflow = mic.underflow;
        uint32_t sw_underflows = mixer.sw_underflows;
        uint32_t pc_underflows = mixer.pc_underflows;
        uint32_t chat_underflows = mixer.chat.underflows;
        uint32_t pc_step = mixer.pc_step_q16;
        dsp_unlock_irq(irq11);
        uint32_t v[13] = {
            parser.audio, parser.status, parser.crc, s2mic_audio_pkts, s2mic_heartbeats,
            mic_received, mic_underflow, sw_underflows, pc_underflows,
            chat_underflows, pio_cur_div_256, pc_step, bus_resets
        };
        for (unsigned i = 0; i < 13u; i++) put32(b + 8u + i * 4u, v[i]);
    }

    len = TU_MIN(len, (uint16_t)sizeof(b));
    memcpy(out, b, len);
    return len;
}

static int32_t clamp_i32(int32_t v, int32_t lo, int32_t hi) {
    return v < lo ? lo : (v > hi ? hi : v);
}

void tud_hid_set_report_cb(uint8_t itf, uint8_t id, hid_report_type_t type, const uint8_t *b, uint16_t len) {
    (void)itf;
    if (id || (type != HID_REPORT_TYPE_FEATURE && type != HID_REPORT_TYPE_OUTPUT) || len < 2u) return;

    if (b[0] == 0x10u && b[1] <= 11u) {
        hid_page = b[1];
    } else if (b[0] == 0x20u && b[1] <= 1u) {
        dsp_mixer_set_test_tone(&mixer, b[1] == 1u);
    } else if (b[0] == 0x21u && len >= 2u && b[1] <= 1u) {
        bool en = (b[1] == 1u);
        if (profile_store.mic_send_enabled != en) {
            profile_store.mic_send_enabled = en;
            if (!en) {
                dsp_chat_set_uart_stream_active(&mixer, false);
            }
            save_store_only_requested = true;
        }
        force_s2mic_hb_now = true;
    } else if (b[0] == 0x30u && b[1] < DSP_PROFILE_SLOTS) {
        uint8_t prev_slot = profile_store.active_slot;
        staged_mask = 0;
        flash_cfg_apply_slot_to_mixer(&profile_store, b[1], &mixer, false);
        if (b[1] != prev_slot) {
            save_store_only_requested = true;
        }
    } else if (b[0] == 0x31u && len >= 3u) {
        uint8_t slot = (b[1] == 0xffu) ? profile_store.active_slot : b[1];
        if (slot < DSP_PROFILE_SLOTS) {
            char tmp[DSP_PROFILE_NAME_LEN];
            memset(tmp, 0, sizeof(tmp));
            unsigned max_copy = len - 2u;
            if (max_copy > DSP_PROFILE_NAME_LEN - 1u) max_copy = DSP_PROFILE_NAME_LEN - 1u;
            memcpy(tmp, b + 2u, max_copy);
            if (b[1] == 0xffu) {
                // Active-slot live name only (RAM): used by Peace '# Preset:' import before an explicit save.
                flash_cfg_sanitize_name(profile_store.live_name, tmp, slot);
            } else {
                flash_cfg_sanitize_name(profile_store.slots[slot].name, tmp, slot);
                profile_store.slots[slot].crc32 = dsp_crc32((const uint8_t *)&profile_store.slots[slot], sizeof(pack_profile_t) - 4u);
                if (slot == profile_store.active_slot) {
                    memcpy(profile_store.live_name, profile_store.slots[slot].name, DSP_PROFILE_NAME_LEN);
                }
                save_store_only_requested = true;
            }
        }
    } else if (b[0] == 0x40u && len >= 13u) {
        uint8_t flg = b[1];
        dsp_params_t np = mixer.params;
        np.eq_enabled       = (flg & 1u) != 0u;
        np.eq_target        = ((flg & 2u) != 0u) ? DSP_EQ_TARGET_GAME_ONLY : DSP_EQ_TARGET_ALL;
        np.master_db_x100   = clamp_i32(get_i16le(b + 2),  DSP_MASTER_DB_MIN_X100,   DSP_MASTER_DB_MAX_X100);
        np.game_db_x100     = clamp_i32(get_i16le(b + 4),  DSP_GAME_DB_MIN_X100,     DSP_GAME_DB_MAX_X100);
        np.pc_trim_db_x100  = clamp_i32(get_i16le(b + 6),  DSP_PC_TRIM_DB_MIN_X100,  DSP_PC_TRIM_DB_MAX_X100);
        np.mic_send_db_x100 = clamp_i32(get_i16le(b + 8),  DSP_MIC_SEND_DB_MIN_X100, DSP_MIC_SEND_DB_MAX_X100);
        int32_t pre_db      = clamp_i32(get_i16le(b + 10), DSP_PREAMP_DB_MIN_X100,   DSP_PREAMP_DB_MAX_X100);
        if (flg & 0x80u) {
            np.user_mute_mask = (uint8_t)(b[12] & DSP_MUTE_ALL_MASK);
        }
        dsp_eq_set_preamp_db_x100(&mixer.eq, pre_db);
        dsp_mixer_set_params(&mixer, &np);
    } else if (b[0] == 0x41u && len >= 14u && b[1] < DSP_EQ_BANDS) {
        dsp_eq_band_def_t d;
        if (decode_band_12b(b + 2u, &d)) {
            dsp_eq_set_band_def(&mixer.eq, b[1], &d);
        }
    } else if (b[0] == 0x42u && len >= 16u) {
        unsigned start_b = b[1] & 0x0fu;
        unsigned count_b = (b[1] >> 4) & 0x07u;
        bool commit_now = (b[1] & 0x80u) != 0u;
        if (start_b == 0u) {
            uint32_t irq = 0;
            dsp_lock_irq(&irq);
            memcpy(staged_defs, mixer.eq.defs, sizeof(staged_defs));
            staged_preamp_db_x100 = mixer.eq.preamp_db_x100;
            dsp_unlock_irq(irq);
            staged_mask = 0u;
        }
        if (count_b >= 1u && count_b <= 4u && start_b + count_b <= DSP_EQ_BANDS &&
            len >= 4u + count_b * 12u) {
            staged_preamp_db_x100 = (int16_t)clamp_i32(get_i16le(b + 2), DSP_PREAMP_DB_MIN_X100, DSP_PREAMP_DB_MAX_X100);
            for (unsigned k = 0; k < count_b; k++) {
                dsp_eq_band_def_t d;
                if (decode_band_12b(b + 4u + k * 12u, &d)) {
                    staged_defs[start_b + k] = d;
                    staged_mask |= (uint16_t)(1u << (start_b + k));
                }
            }
            if (commit_now && staged_mask == ((1u << DSP_EQ_BANDS) - 1u)) {
                dsp_eq_commit_defs(&mixer.eq, staged_preamp_db_x100, staged_defs);
                staged_mask = 0u;
            }
        }
    } else if (b[0] == 0x50u && b[1] == 0xa5u) {
        uint8_t slot = (len >= 3u && b[2] < DSP_PROFILE_SLOTS) ? b[2] : profile_store.active_slot;
        save_slot_has_name = false;
        if (len >= 5u && b[3] == 1u) {
            // Extended form: [0x50, 0xa5, slot, 1, name...] saves slot and name atomically.
            memset(save_slot_name_override, 0, sizeof(save_slot_name_override));
            unsigned max_copy = len - 4u;
            if (max_copy > DSP_PROFILE_NAME_LEN - 1u) max_copy = DSP_PROFILE_NAME_LEN - 1u;
            memcpy(save_slot_name_override, b + 4u, max_copy);
            save_slot_has_name = (save_slot_name_override[0] != '\0');
        }
        save_slot_requested = (int16_t)slot;
    } else if (b[0] == 0x51u && b[1] == 0xa5u) {
        revert_requested = true;
    } else if (b[0] == 0x52u && b[1] == 0xa5u) {
        reset_mode_requested = (len >= 3u && b[2] == 1u) ? 1 : 0;
    } else if (b[0] == 0x53u && b[1] == 0xa5u) {
        uint32_t irq = 0;
        dsp_lock_irq(&irq);
        mixer.clip_count = 0;
        dsp_unlock_irq(irq);
    } else if (b[0] == 0x7fu && len >= 2u && b[1] == 0xa5u) {
        gpio_put(PIN_AUDIO_MUTE, 0);
        uint32_t boot_t = time_us_32();
        boot_requested = boot_t ? boot_t : 1u;
    }
}

int main(void) {
#ifdef PICO_SMPS_MODE_PIN
    // Force onboard 3V3 SMPS into fixed-frequency PWM mode to minimize audio rail ripple
    gpio_init(PICO_SMPS_MODE_PIN);
    gpio_set_dir(PICO_SMPS_MODE_PIN, GPIO_OUT);
    gpio_put(PICO_SMPS_MODE_PIN, 1);
#endif

    // Keep headphone amp cleanly muted during initialization
    gpio_init(PIN_AUDIO_MUTE);
    gpio_set_dir(PIN_AUDIO_MUTE, GPIO_OUT);
    gpio_put(PIN_AUDIO_MUTE, 0);

    // Keep GP0 as safe input until valid S2AUD002 frames arrive on GP1
    gpio_init(PIN_UART_TX);
    gpio_set_dir(PIN_UART_TX, GPIO_IN);
    gpio_pull_up(PIN_UART_TX);

    uint spin_num = (uint)spin_lock_claim_unused(true);
    dsp_spinlock = spin_lock_instance(spin_num);

    selftest_line = pack_selftest_run(&mixer, &mic);
    dsp_mixer_init(&mixer);
    rx_usb_init(&mic);
    rx_parser_reset(&parser);
    flash_cfg_load_store(&profile_store, &mixer);

    // Configure PIO0 SM0 for 48 kHz 32-bit 64fs Philips I2S
    pio_offset = pio_add_program(pio0, &i2s_out_32_program);
    pio_gpio_init(pio0, PIN_I2S_DATA);
    pio_gpio_init(pio0, PIN_I2S_BCK);
    pio_gpio_init(pio0, PIN_I2S_LRCK);
    pio_sm_set_consecutive_pindirs(pio0, 0, PIN_I2S_DATA, 1, true);
    pio_sm_set_consecutive_pindirs(pio0, 0, PIN_I2S_BCK, 2, true);

    uint64_t target_hz = 48000ULL * 128ULL;
    uint32_t sys_hz = clock_get_hz(clk_sys);
    pio_base_div_256 = (uint32_t)(((uint64_t)sys_hz * 256ULL + (target_hz / 2ULL)) / target_hz);
    pio_cur_div_256 = pio_base_div_256;

    dma_i2s_a = dma_claim_unused_channel(true);
    dma_i2s_b = dma_claim_unused_channel(true);
    i2s_prepare_channels();

    // Launch Core 1 dedicated SRAM DSP engine (never touches XIP Flash)
    multicore_launch_core1(core1_entry);
    while (!core1_ready) {
        tight_loop_contents();
    }

    // Unmute PAM8908 after I2S clocks stabilize (stay muted if selftest failed)
    sleep_ms(20);
    if (selftest_line == 0u) {
        gpio_put(PIN_AUDIO_MUTE, 1);
    }

    // Initialize UART0 at 3 Mbps (GP1 RX endless DMA + contention-guarded GP0 TX DMA)
    baud = uart_init(uart0, 3000000);
    uart_set_format(uart0, 8, 1, UART_PARITY_NONE);
    uart_set_hw_flow(uart0, false, false);
    uart_set_fifo_enabled(uart0, true);
    uart_dma_ch = dma_claim_unused_channel(true);
    uart_tx_dma_ch = dma_claim_unused_channel(true);

    uart_rx_setup();
    dsp_sw_set_active(&mixer, true);

    const tusb_rhport_init_t init = { .role = TUSB_ROLE_DEVICE, .speed = TUSB_SPEED_FULL };
    tusb_init(0, &init);

    uint32_t now0 = time_us_32();
    loop_last = now0;
    last_servo_us = now0;
    last_rx_byte_us = now0;
    last_s2mic_tx_us = now0;

    while (true) {
        uint32_t now = time_us_32();
        uint32_t gap = now - loop_last;
        loop_last = now;
        if (gap > loop_max_us) loop_max_us = gap;

        if (usb_bus_reset_req != 0u) {
            uint32_t irq = save_and_disable_interrupts();
            uint8_t req = usb_bus_reset_req;
            usb_bus_reset_req = 0u;
            restore_interrupts(irq);
            reset_usb_host_state((req & 2u) != 0u);
        }

        uart_poll();
        reverse_uart_poll(time_us_32());
        pio_clock_servo_poll(time_us_32());
        tud_task();

        uint32_t post_usb_now = time_us_32();
        if (tud_mounted() && mic_active && !suspended && (uint32_t)(post_usb_now - last_mic_tx_us) > 5000u) {
            uint32_t irq = save_and_disable_interrupts();
            tu_fifo_t *ff = tud_audio_n_get_ep_in_ff(0);
            if (mic_active && !suspended && (uint32_t)(time_us_32() - last_mic_tx_us) > 5000u &&
                ff != NULL && tu_fifo_count(ff) == 0u) {
                tud_audio_n_clear_ep_in_ff(0);
                fill_mic();
                last_mic_tx_us = time_us_32();
                mic_recoveries++;
            }
            restore_interrupts(irq);
        }

        if (revert_requested) {
            revert_requested = false;
            staged_mask = 0;
            flash_cfg_apply_slot_to_mixer(&profile_store, profile_store.active_slot, &mixer, false);
        }

        if (reset_mode_requested >= 0) {
            int8_t mode = reset_mode_requested;
            reset_mode_requested = -1;
            staged_mask = 0;
            if (mode == 1) {
                flash_cfg_reset_all_keep_seq(&profile_store);
                flash_cfg_apply_slot_to_mixer(&profile_store, 0u, &mixer, false);
                if (flash_cfg_save_store(&profile_store)) flash_saves++;
                force_s2mic_hb_now = true;
                uart_rx_resync_after_flash();
                loop_last = time_us_32();
            } else {
                pack_profile_t def_prof;
                flash_cfg_default_profile(&def_prof, profile_store.active_slot);
                memcpy(profile_store.live_name, def_prof.name, DSP_PROFILE_NAME_LEN);
                dsp_eq_commit_defs(&mixer.eq, def_prof.preamp_db_x100, def_prof.bands);
                dsp_params_t np = mixer.params;
                np.master_db_x100 = def_prof.master_db_x100;
                np.game_db_x100 = def_prof.game_db_x100;
                np.pc_trim_db_x100 = def_prof.pc_trim_db_x100;
                np.mic_send_db_x100 = def_prof.mic_send_db_x100;
                np.eq_enabled = false;
                np.eq_target = DSP_EQ_TARGET_ALL;
                dsp_mixer_set_params(&mixer, &np);
            }
        }

        if (save_slot_requested >= 0) {
            uint8_t slot = (uint8_t)save_slot_requested;
            save_slot_requested = -1;
            save_store_only_requested = false;
            if (flash_cfg_save_slot_named(&profile_store, slot, &mixer, save_slot_has_name ? save_slot_name_override : NULL)) {
                flash_saves++;
            }
            save_slot_has_name = false;
            uart_rx_resync_after_flash();
            loop_last = time_us_32();
        } else if (save_store_only_requested) {
            save_store_only_requested = false;
            if (flash_cfg_save_store(&profile_store)) {
                flash_saves++;
            }
            uart_rx_resync_after_flash();
            loop_last = time_us_32();
        }

        if (boot_requested && (uint32_t)(time_us_32() - boot_requested) > 25000u) {
            reset_usb_boot(0, 0);
        }
    }
}
