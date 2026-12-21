// SPDX-License-Identifier: MIT
// Copyright (c) 2026 mugicha_xtx
#include <string.h>
#include "pico/stdlib.h"
#include "pico/bootrom.h"
#include "pico/rand.h"
#include "hardware/sync.h"
#include "hardware/uart.h"
#include "hardware/dma.h"
#include "tusb.h"
#include "device/dcd.h"
#include "bridge_core.h"

extern const tusb_desc_device_t probe_device_descriptor;

static bridge_queue_t queue;
static bridge_queue_t pending_queue; // M-10: holds newly arrived PCM during session-start transition
static bridge_mic_parser_t mic_parser;
static bridge_mic_ring_t mic_ring;

// RP2350 endless mode UART RX ring (2048 x uint16_t = 4096 B aligned)
static volatile uint16_t rx_ring[2048] __attribute__((aligned(4096)));

typedef struct {
    uint64_t session, index, last_rx;
    uint32_t seq, qdrop, stale, shorts, zlp, bad, dma_errors, gaps, high, boundary_drop;
    uint32_t callback_max, queue_age_max, loop_max;
    uint32_t tx_age_max, tx_starts, tx_age_buckets[5];
    uint32_t mic_usb_packets, mic_usb_silence, mic_recoveries, rx_uart_errors, rx_overruns;
    uint16_t flags, pending_flags;
    bool enabled, alt, alt_mic, suspended, pending;
    uint8_t target_state, state;
} state_t;

static volatile state_t s;
static volatile uint32_t last_mic_tx_us;
static uint32_t baud, last_status, rx_poll_last;
static uint64_t last_s2mic_us64 = 0;
static uint32_t last_reported_link_bits = 0xffffffffu;
static bool s2mic_link_alive = false;
static bool s2mic_mic_alive = false;
static bool status_dirty = true;
static int channel_tx = -1, channel_rx = -1, active = -1, ready = -1;
static unsigned rx_cursor = 0, rx_prev_write = 0, rx_available = 0;
static uint8_t wire[2][256];
static unsigned wire_size[2];
static bridge_pcm_t ready_meta;
static uint32_t dma_started = 0;
static uint32_t boot_requested = 0;
static bool end_sent = false;
static uint16_t last_hid_tag = 0;
static uint32_t last_hid_crc = 0;

volatile bool g_tx_usb_mic_enabled = false;
static volatile bool desired_usb_mic = false;
static volatile uint8_t usb_bus_reset_req = 0;
static bool usb_reenum_active = false;
static bool usb_mode_ever_switched = false;
static uint32_t usb_reenum_start_us = 0;
static uint32_t last_usb_mode_change_us = 0;

static void safe_abort_dma(int ch) {
    if (ch < 0) return;
    hw_clear_bits(&dma_hw->ch[(uint)ch].al1_ctrl, DMA_CH0_CTRL_TRIG_EN_BITS);
    dma_channel_abort((uint)ch);
}

static void rx_dma_start(void) {
    safe_abort_dma(channel_rx);
    // #7: Drain residual UART0 RX FIFO bytes and clear sticky error flags after DMA stops.
    while (uart_is_readable(uart0)) (void)uart_get_hw(uart0)->dr;
    uart_get_hw(uart0)->rsr = 0;
    dma_channel_config cr = dma_channel_get_default_config((uint)channel_rx);
    channel_config_set_transfer_data_size(&cr, DMA_SIZE_16);
    channel_config_set_read_increment(&cr, false);
    channel_config_set_write_increment(&cr, true);
    channel_config_set_ring(&cr, true, 12); // 2^12 = 4096 bytes
    channel_config_set_dreq(&cr, uart_get_dreq(uart0, false));
    dma_channel_configure((uint)channel_rx, &cr, rx_ring, &uart_get_hw(uart0)->dr,
                          dma_encode_endless_transfer_count(), true);
    rx_cursor = 0;
    rx_prev_write = 0;
    rx_available = 0;
    rx_poll_last = time_us_32();
}

static void uart_setup(void) {
    baud = uart_init(uart0, 3000000);
    uart_set_format(uart0, 8, 1, UART_PARITY_NONE);
    uart_set_hw_flow(uart0, false, false);
    uart_set_fifo_enabled(uart0, true);

    // Pin 1 (GP0): 3 Mbps UART0 TX to Pico2 GP1 (2 mA slow slew minimizes EMI)
    gpio_set_function(0, GPIO_FUNC_UART);
    gpio_set_drive_strength(0, GPIO_DRIVE_STRENGTH_2MA);
    gpio_set_slew_rate(0, GPIO_SLEW_RATE_SLOW);

    // Pin 2 (GP1): 3 Mbps UART0 RX from Pico2 GP0 (pull-up keeps idle high if 3rd wire omitted)
    gpio_pull_up(1);
    gpio_set_function(1, GPIO_FUNC_UART);
    while (uart_is_readable(uart0)) (void)uart_get_hw(uart0)->dr;
    uart_get_hw(uart0)->rsr = 0;

    dma_channel_config ct = dma_channel_get_default_config((uint)channel_tx);
    channel_config_set_transfer_data_size(&ct, DMA_SIZE_8);
    channel_config_set_read_increment(&ct, true);
    channel_config_set_write_increment(&ct, false);
    channel_config_set_dreq(&ct, uart_get_dreq(uart0, true));
    dma_channel_configure((uint)channel_tx, &ct, &uart_get_hw(uart0)->dr, NULL, 0, false);

    bridge_mic_parser_reset(&mic_parser);
    rx_dma_start();
}

static void transition(uint8_t state, uint16_t reason) {
    uint32_t irq = save_and_disable_interrupts();
    s.enabled = false;
    s.pending = true;
    s.target_state = state;
    s.flags |= reason;
    s.pending_flags |= reason;
    if (state != 2u && state != 5u) {
        bridge_pcm_t drop_p;
        while (bridge_pop(&pending_queue, &drop_p)) {}
    }
    restore_interrupts(irq);
}

static state_t snapshot(void) {
    uint32_t irq = save_and_disable_interrupts();
    state_t x = s;
    restore_interrupts(irq);
    return x;
}

static uint32_t current_link_bits(uint64_t now64) {
    // M-03: Latch expiration in 64-bit time so 32-bit timer wrap (~71m35s) never re-enables RX_OK.
    if (s2mic_link_alive && (now64 - last_s2mic_us64) > 1500000u) {
        s2mic_link_alive = false;
    }
    return (s2mic_link_alive ? BRIDGE_LINK_BIT_RX_OK : 0u) |
           (s.alt_mic && !s.suspended && g_tx_usb_mic_enabled ? BRIDGE_LINK_BIT_MIC_ACTIVE : 0u) |
           (g_tx_usb_mic_enabled ? BRIDGE_LINK_BIT_MIC_ENABLED : 0u);
}

static void fill_tx_mic(void) {
    uint8_t pcm[100];
    unsigned real = 0;
    unsigned samples = bridge_mic_ring_packet_unlocked(&mic_ring, pcm, &real);
    s.mic_usb_silence += samples - real;
    unsigned wrote = tud_audio_write(pcm, (uint16_t)(samples * 2u));
    if (wrote != samples * 2u) {
        tud_audio_clear_ep_in_ff();
        bridge_mic_ring_flush_unlocked(&mic_ring);
    }
}

static void on_mic_uart_pkt(const bridge_mic_pkt_t *pkt, void *ctx) {
    (void)ctx;
    last_s2mic_us64 = time_us_64();
    s2mic_link_alive = true;
    s2mic_mic_alive = true;
    if ((pkt->flags & BRIDGE_MIC_FLAG_CFG_VALID) != 0u) {
        desired_usb_mic = (pkt->flags & BRIDGE_MIC_FLAG_USB_ENABLE) != 0u;
    }
    uint32_t irq = save_and_disable_interrupts();
    if (g_tx_usb_mic_enabled && pkt->type == 1u && pkt->size > 0u) {
        bridge_mic_ring_push_seq_unlocked(&mic_ring, pkt->seq, pkt->pcm, pkt->size);
    } else if (pkt->type == 2u) {
        bridge_mic_ring_note_ctrl_seq_unlocked(&mic_ring, pkt->seq, (pkt->flags & 2u) != 0u);
    }
    if (pkt->flags & 2u) {
        mic_ring.ended = true;
    }
    restore_interrupts(irq);
}

static void rx_poll(void) {
    uint32_t now = time_us_32();
    if ((uint32_t)(now - rx_poll_last) > 5000u || !dma_channel_is_busy((uint)channel_rx)) {
        s.rx_overruns++;
        bridge_mic_parser_reset(&mic_parser);
        uint32_t irq = save_and_disable_interrupts();
        bridge_mic_ring_flush_unlocked(&mic_ring);
        restore_interrupts(irq);
        rx_dma_start();
        return;
    }
    rx_poll_last = now;

    unsigned write = (unsigned)(((uintptr_t)dma_channel_hw_addr((uint)channel_rx)->write_addr - (uintptr_t)rx_ring) / 2u);
    write &= 2047u;
    rx_available += (write - rx_prev_write) & 2047u;
    rx_prev_write = write;
    if (rx_available > 2048u - 256u) {
        s.rx_overruns++;
        bridge_mic_parser_reset(&mic_parser);
        uint32_t irq = save_and_disable_interrupts();
        bridge_mic_ring_flush_unlocked(&mic_ring);
        restore_interrupts(irq);
        rx_dma_start();
        return;
    }

    unsigned count = rx_available;
    if (count > 128u) count = 128u;
    uint16_t scratch[128];
    for (unsigned i = 0; i < count; i++) scratch[i] = rx_ring[(rx_cursor + i) & 2047u];
    rx_cursor = (rx_cursor + count) & 2047u;
    rx_available -= count;

    for (unsigned i = 0; i < count; i++) {
        if (scratch[i] & 0xf00u) {
            s.rx_uart_errors++;
            uart_get_hw(uart0)->rsr = 0;
            bridge_mic_parser_reset(&mic_parser);
            uint32_t irq = save_and_disable_interrupts();
            bridge_mic_ring_flush_unlocked(&mic_ring);
            restore_interrupts(irq);
            continue;
        }
        uint8_t byte = (uint8_t)scratch[i];
        bridge_mic_feed(&mic_parser, &byte, 1u, on_mic_uart_pkt, NULL);
    }

    uint32_t lbits = current_link_bits(time_us_64());
    if (lbits != last_reported_link_bits) {
        status_dirty = true;
    }
}

static void start_ready(void) {
    if (active >= 0 || ready < 0) return;
    uint32_t age = time_us_32() - ready_meta.us;
    if (ready_meta.size && age >= 4000u) {
        s.stale += ready_meta.size / 4u;
        ready = -1;
        return;
    }
    if (ready_meta.size) {
        if (age > s.tx_age_max) s.tx_age_max = age;
        s.tx_starts++;
        const uint32_t limits[] = {250, 500, 1000, 2000, 4000};
        for (unsigned i = 0; i < 5; i++) if (age <= limits[i]) s.tx_age_buckets[i]++;
    }
    active = ready;
    ready = -1;
    dma_started = time_us_32();
    dma_channel_set_read_addr((uint)channel_tx, wire[active], false);
    dma_channel_set_trans_count((uint)channel_tx, wire_size[active], true);
}

static void status_packet(bool end) {
    uint64_t now64 = time_us_64();
    uint32_t now = (uint32_t)now64;
    state_t x = snapshot();
    uint32_t lbits = current_link_bits(now64);
    last_reported_link_bits = lbits;
    status_dirty = false;

    bridge_pcm_t p = {.session = x.session, .index = x.index, .seq = x.seq, .us = now, .size = 64};
    uint64_t age = x.last_rx ? time_us_64() - x.last_rx : UINT64_MAX;
    uint32_t state_and_ver = ((uint32_t)x.state) | lbits | ((uint32_t)probe_device_descriptor.bcdDevice << 16);
    uint32_t mic_diag = (mic_parser.audio_pkts & 0xffffu) |
                        ((mic_parser.crc_errors & 0xffu) << 16) |
                        ((mic_ring.underflows & 0xffu) << 24);
    uint32_t v[16] = {
        48000, 2, 16, baud, state_and_ver, bridge_count(&queue), x.high,
        x.qdrop, x.stale, x.shorts, x.zlp, x.bad, x.dma_errors, x.gaps,
        age > UINT32_MAX ? UINT32_MAX : (uint32_t)age, mic_diag
    };
    for (unsigned i = 0; i < 16; i++) bridge_put32(p.pcm + i * 4, v[i]);
    int b = active == 0 ? 1 : 0;
    wire_size[b] = bridge_encode(wire[b], &p, 2, (x.enabled ? 1 : 0) | (x.flags & 6) | (end ? 8 : 0), x.qdrop + x.stale, x.bad);
    ready = b;
    ready_meta.size = 0;
    last_status = now;
}

static void pump(void) {
    uint32_t now = time_us_32();
    if (active >= 0 && !dma_channel_is_busy((uint)channel_tx)) active = -1;
    if (active >= 0 && (uint32_t)(now - dma_started) > 5000u) {
        safe_abort_dma(channel_tx);
        safe_abort_dma(channel_rx);
        active = -1;
        uart_deinit(uart0);
        uart_setup();
        s.dma_errors++;
        transition(5, 4);
    }
    if (s.pending) {
        if (ready >= 0) {
            if (ready_meta.size) s.stale += ready_meta.size / 4u;
            ready = -1;
        }
        bridge_pcm_t p;
        while (bridge_pop(&queue, &p)) s.stale += p.size / 4u;
        if (active >= 0) return;
        if (!end_sent) {
            status_packet(true);
            start_ready();
            end_sent = true;
            return;
        }
        uint32_t irq = save_and_disable_interrupts();
        uint64_t now64 = time_us_64();
        uint32_t now32 = (uint32_t)now64;
        s.session++;
        if (!s.session) s.session = 1;
        s.index = 0;
        s.seq = 0;
        s.last_rx = 0;
        s.state = s.target_state;
        s.flags = s.pending_flags;
        s.pending_flags = 0;
        bool next_enabled = s.alt && (s.target_state == 2u || s.target_state == 5u);
        // M-10: Replay PCM that arrived during the start-of-session transition into the new session.
        bridge_pcm_t staged_p;
        while (bridge_pop(&pending_queue, &staged_p)) {
            if (!next_enabled || (uint32_t)(now32 - staged_p.us) >= 4000u) {
                s.stale += staged_p.size / 4u;
                continue;
            }
            staged_p.session = s.session;
            staged_p.index = s.index;
            staged_p.seq = s.seq++;
            s.index += staged_p.size / 4u;
            s.last_rx = now64;
            s.state = 3;
            if (!bridge_push(&queue, &staged_p)) {
                s.qdrop += staged_p.size / 4u;
            }
        }
        s.enabled = next_enabled;
        s.pending = false;
        restore_interrupts(irq);
        end_sent = false;
        status_packet(false);
        start_ready();
        return;
    }
    start_ready();
    if (ready >= 0) return;

    // Minimal 250 ms keepalive when idle; immediate notification when link or mic state flips
    if (status_dirty || (uint32_t)(now - last_status) >= 250000u) {
        status_packet(false);
        start_ready();
        return;
    }

    bridge_pcm_t p;
    if (bridge_pop(&queue, &p)) {
        uint32_t age = time_us_32() - p.us;
        if (age > s.queue_age_max) s.queue_age_max = age;
        if (p.session != s.session || age >= 4000u) {
            s.stale += p.size / 4u;
            return;
        }
        state_t x = snapshot();
        int b = active == 0 ? 1 : 0;
        wire_size[b] = bridge_encode(wire[b], &p, 1, 1 | (x.flags & 6), x.qdrop + x.stale, x.bad);
        ready = b;
        ready_meta = p;
        start_ready();
    }
}

bool tud_audio_rx_done_isr(uint8_t port, uint16_t n, uint8_t func, uint8_t ep, uint8_t alt) {
    (void)port; (void)func; (void)ep; (void)alt;
    uint32_t start = time_us_32();
    bridge_pcm_t p;
    if (n > BRIDGE_PCM || n % 4u || tud_audio_available() != n) goto bad;
    if (tud_audio_read(p.pcm, n) != n || tud_audio_available() != 0u) goto bad;
    if (!n) { s.zlp++; goto done; }
    if (!s.enabled) {
        if (s.pending && s.alt && (s.target_state == 2u || s.target_state == 5u)) {
            p.session = 0;
            p.index = 0;
            p.seq = 0;
            p.us = start;
            p.size = n;
            if (!bridge_push(&pending_queue, &p)) {
                s.boundary_drop += n / 4u;
            }
        } else {
            s.boundary_drop += n / 4u;
        }
        goto done;
    }
    uint64_t now = time_us_64();
    if (s.last_rx && now - s.last_rx > 2000u) s.gaps++;
    p.session = s.session;
    p.index = s.index;
    p.seq = s.seq++;
    p.us = start;
    p.size = n;
    s.index += n / 4u;
    s.last_rx = now;
    s.state = 3;
    if (n < BRIDGE_PCM) s.shorts++;
    if (!bridge_push(&queue, &p)) s.qdrop += n / 4u;
    unsigned count = bridge_count(&queue);
    if (count > s.high) s.high = count;
    goto done;
bad:
    tud_audio_clear_ep_out_ff();
    s.bad++;
    transition(5, 2);
done:;
    uint32_t elapsed = time_us_32() - start;
    if (elapsed > s.callback_max) s.callback_max = elapsed;
    return true;
}

bool tud_audio_tx_done_isr(uint8_t port, uint16_t n, uint8_t func, uint8_t ep, uint8_t alt) {
    (void)port; (void)func; (void)ep; (void)alt;
    uint32_t start = time_us_32();
    last_mic_tx_us = start;
    if (s.alt_mic && !s.suspended) {
        if (n >= 94u && n <= 100u && (n & 1u) == 0u) {
            s.mic_usb_packets++;
        }
        fill_tx_mic();
    }
    uint32_t elapsed = time_us_32() - start;
    if (elapsed > s.callback_max) s.callback_max = elapsed;
    return true;
}

bool tud_audio_set_itf_cb(uint8_t port, const tusb_control_request_t *r) {
    (void)port;
    uint8_t itf = TU_U16_LOW(r->wIndex);
    uint8_t alt = TU_U16_LOW(r->wValue);
    if (alt > 1u) return false;
    if (itf == 1u) {
        uint32_t irq1 = save_and_disable_interrupts();
        s.suspended = false;
        bool alt_changed = ((alt != 0u) != s.alt);
        if (alt_changed) s.alt = (alt != 0u);
        restore_interrupts(irq1);
        if (alt_changed) transition(s.alt ? 2 : 1, 0);
        return true;
    }
    if (itf == 2u && g_tx_usb_mic_enabled) {
        uint32_t irq = save_and_disable_interrupts();
        s.suspended = false;
        s.alt_mic = (alt == 1u);
        mic_ring.active = s.alt_mic;
        bridge_mic_ring_flush_unlocked(&mic_ring);
        if (s.alt_mic) {
            last_mic_tx_us = time_us_32();
            tud_audio_clear_ep_in_ff();
            tu_fifo_set_overwritable(tud_audio_get_ep_in_ff(), false);
            fill_tx_mic();
        }
        status_dirty = true;
        restore_interrupts(irq);
        return true;
    }
    return false;
}

bool tud_audio_set_itf_close_ep_cb(uint8_t port, const tusb_control_request_t *r) {
    (void)port;
    uint8_t itf = TU_U16_LOW(r->wIndex);
    // #9: Clean up the closing interface regardless of the incoming alt setting (handles alt=1 -> alt=1 resets).
    if (itf == 1u) {
        uint32_t irq1 = save_and_disable_interrupts();
        s.alt = false;
        restore_interrupts(irq1);
        transition(1, 0);
        return true;
    }
    if (itf == 2u) {
        uint32_t irq = save_and_disable_interrupts();
        s.alt_mic = false;
        mic_ring.active = false;
        bridge_mic_ring_flush_unlocked(&mic_ring);
        status_dirty = true;
        restore_interrupts(irq);
        return true;
    }
    return true;
}

static void reset_host_usb(uint8_t next_state) {
    uint32_t irq = save_and_disable_interrupts();
    s.alt = false;
    s.alt_mic = false;
    s.suspended = false;
    mic_ring.active = false;
    bridge_mic_ring_flush_unlocked(&mic_ring);
    bridge_mic_ring_set_mute_unlocked(&mic_ring, 0, false);
    bridge_mic_ring_set_mute_unlocked(&mic_ring, 1, false);
    bridge_mic_ring_set_vol_q8_unlocked(&mic_ring, 0, 0);
    bridge_mic_ring_set_vol_q8_unlocked(&mic_ring, 1, 0);
    status_dirty = true;
    restore_interrupts(irq);
    transition(next_state, 0);
}

static void drain_pending_usb_bus_reset(void) {
    if (usb_bus_reset_req == 0u) return;
    uint32_t irq = save_and_disable_interrupts();
    uint8_t req = usb_bus_reset_req;
    usb_bus_reset_req = 0u;
    restore_interrupts(irq);
    if (req != 0u) reset_host_usb(0);
}

void tud_mount_cb(void) {
    drain_pending_usb_bus_reset();
    uint32_t irq = save_and_disable_interrupts();
    s.suspended = false;
    bool need_transition = !s.alt;
    restore_interrupts(irq);
    if (need_transition) transition(1, 0);
}

void tud_event_hook_cb(uint8_t port, uint32_t event, bool in_isr) {
    (void)port; (void)in_isr;
    if (event == DCD_EVENT_BUS_RESET_START || event == DCD_EVENT_BUS_RESET_END) {
        // Defer reset_host_usb() to thread mode so RP2350 DCP double registers are never touched in USBCTRL_IRQ.
        s.alt = false;
        s.alt_mic = false;
        s.suspended = false;
        mic_ring.active = false;
        usb_bus_reset_req = 1u;
    }
}

void tud_umount_cb(void) {
    reset_host_usb(0);
}

void tud_suspend_cb(bool remote) {
    (void)remote;
    uint32_t irq = save_and_disable_interrupts();
    s.suspended = true;
    mic_ring.active = false;
    bridge_mic_ring_flush_unlocked(&mic_ring);
    status_dirty = true;
    restore_interrupts(irq);
    transition(4, 0);
}

void tud_resume_cb(void) {
    uint32_t irq = save_and_disable_interrupts();
    s.suspended = false;
    mic_ring.active = s.alt_mic;
    bridge_mic_ring_flush_unlocked(&mic_ring);
    if (s.alt_mic) {
        last_mic_tx_us = time_us_32();
        tud_audio_clear_ep_in_ff();
        fill_tx_mic();
    }
    status_dirty = true;
    restore_interrupts(irq);
    transition(s.alt ? 2 : 1, 0);
}

static bool rate_request(const tusb_control_request_t *r) {
    uint8_t ep = TU_U16_LOW(r->wIndex);
    return (ep == 0x01u || ep == 0x81u) && r->wValue == 0x0100u && r->wLength == 3u;
}

bool tud_audio_set_req_ep_cb(uint8_t port, const tusb_control_request_t *r, uint8_t *b) {
    (void)port;
    return rate_request(r) && r->bRequest == AUDIO10_CS_REQ_SET_CUR &&
           b[0] == 0x80u && b[1] == 0xbbu && b[2] == 0x00u;
}

bool tud_audio_get_req_ep_cb(uint8_t port, const tusb_control_request_t *r) {
    if (!rate_request(r)) return false;
    if (r->bRequest == AUDIO10_CS_REQ_GET_CUR ||
        r->bRequest == AUDIO10_CS_REQ_GET_MIN ||
        r->bRequest == AUDIO10_CS_REQ_GET_MAX) {
        uint8_t b[] = {0x80u, 0xbbu, 0x00u};
        return tud_audio_buffer_and_schedule_control_xfer(port, r, b, 3u);
    }
    if (r->bRequest == AUDIO10_CS_REQ_GET_RES) {
        uint8_t b[] = {0x00u, 0x00u, 0x00u};
        return tud_audio_buffer_and_schedule_control_xfer(port, r, b, 3u);
    }
    return false;
}

bool tud_audio_get_req_entity_cb(uint8_t port, const tusb_control_request_t *r) {
    uint8_t entity = TU_U16_HIGH(r->wIndex);
    uint8_t ctrl = TU_U16_HIGH(r->wValue);
    uint8_t ch = TU_U16_LOW(r->wValue);
    if (entity != 0x04u || ch > 1u) return false;

    if (ctrl == AUDIO10_FU_CTRL_MUTE && r->bRequest == AUDIO10_CS_REQ_GET_CUR) {
        uint8_t m = (uint8_t)((mic_ring.mute_mask >> ch) & 1u);
        return tud_audio_buffer_and_schedule_control_xfer(port, r, &m, 1u);
    }
    if (ctrl == AUDIO10_FU_CTRL_VOLUME) {
        int16_t val = 0;
        if (r->bRequest == AUDIO10_CS_REQ_GET_CUR) val = mic_ring.vol_q8[ch];
        else if (r->bRequest == AUDIO10_CS_REQ_GET_MIN) val = BRIDGE_MIC_VOL_Q8_MIN;
        else if (r->bRequest == AUDIO10_CS_REQ_GET_MAX) val = BRIDGE_MIC_VOL_Q8_MAX;
        else if (r->bRequest == AUDIO10_CS_REQ_GET_RES) val = 128;
        else return false;
        return tud_audio_buffer_and_schedule_control_xfer(port, r, &val, 2u);
    }
    return false;
}

bool tud_audio_set_req_entity_cb(uint8_t port, const tusb_control_request_t *r, uint8_t *buf) {
    (void)port;
    uint8_t entity = TU_U16_HIGH(r->wIndex);
    uint8_t ctrl = TU_U16_HIGH(r->wValue);
    uint8_t ch = TU_U16_LOW(r->wValue);
    if (entity != 0x04u || ch > 1u || r->bRequest != AUDIO10_CS_REQ_SET_CUR) return false;

    if (ctrl == AUDIO10_FU_CTRL_MUTE && r->wLength == 1u) {
        uint32_t irq = save_and_disable_interrupts();
        bridge_mic_ring_set_mute_unlocked(&mic_ring, ch, buf[0] != 0u);
        restore_interrupts(irq);
        return true;
    }
    if (ctrl == AUDIO10_FU_CTRL_VOLUME && r->wLength == 2u) {
        int16_t vq8 = (int16_t)((uint16_t)buf[0] | ((uint16_t)buf[1] << 8));
        uint32_t irq = save_and_disable_interrupts();
        bridge_mic_ring_set_vol_q8_unlocked(&mic_ring, ch, vq8);
        restore_interrupts(irq);
        return true;
    }
    return false;
}

uint16_t tud_hid_get_report_cb(uint8_t itf, uint8_t id, hid_report_type_t type, uint8_t *out, uint16_t len) {
    (void)itf;
    if (id || (type != HID_REPORT_TYPE_FEATURE && type != HID_REPORT_TYPE_INPUT)) return 0;
    state_t x = snapshot();
    uint32_t lbits = current_link_bits(time_us_64());
    uint8_t r[63] = {0};
    memcpy(r, "S2B5", 4);
    r[4] = 3;
    r[5] = x.state;
    r[6] = (uint8_t)(lbits >> 8);
    r[7] = (uint8_t)(probe_device_descriptor.bcdDevice & 0xffu);
    bridge_put32(r + 8, x.callback_max);
    bridge_put32(r + 12, x.loop_max);
    bridge_put32(r + 16, x.queue_age_max);
    bridge_put32(r + 20, x.boundary_drop);
    bridge_put32(r + 24, x.bad);
    bridge_put32(r + 28, x.qdrop + x.stale);
    bridge_put32(r + 32, x.tx_age_max);
    bridge_put32(r + 36, x.tx_starts);
    bridge_put32(r + 40, mic_parser.audio_pkts);
    bridge_put32(r + 44, mic_parser.heartbeats);
    bridge_put32(r + 48, mic_parser.crc_errors);
    bridge_put32(r + 52, x.mic_usb_packets);
    bridge_put32(r + 56, mic_ring.underflows);
    r[60] = (uint8_t)((probe_device_descriptor.bcdDevice >> 8) & 0xffu);
    len = TU_MIN(len, 63);
    memcpy(out, r, len);
    return len;
}

void tud_hid_set_report_cb(uint8_t itf, uint8_t id, hid_report_type_t type, const uint8_t *b, uint16_t len) {
    (void)itf;
    // B-06: Require full 63-byte report with framing marker, fresh non-zero tag, and IEEE CRC32.
    if (id || (type != HID_REPORT_TYPE_FEATURE && type != HID_REPORT_TYPE_OUTPUT) || len != 63u) return;
    if (b[56] != 0xb2u) return;
    uint16_t req_tag = (uint16_t)((uint16_t)b[57] | ((uint16_t)b[58] << 8));
    uint32_t crc = (uint32_t)b[59] | ((uint32_t)b[60] << 8) |
                   ((uint32_t)b[61] << 16) | ((uint32_t)b[62] << 24);
    if (req_tag == 0u || bridge_crc(b, 59u) != crc) return;
    if (req_tag == last_hid_tag && crc == last_hid_crc) return;
    last_hid_tag = req_tag;
    last_hid_crc = crc;

    if (b[0] == 0x7fu && b[1] == 0xa5u) {
        uint32_t boot_t = time_us_32();
        boot_requested = boot_t ? boot_t : 1u;
    }
}

int main(void) {
#ifdef PICO_SMPS_MODE_PIN
    gpio_init(PICO_SMPS_MODE_PIN);
    gpio_set_dir(PICO_SMPS_MODE_PIN, GPIO_OUT);
    gpio_put(PICO_SMPS_MODE_PIN, 1);
#endif

    s.session = get_rand_64();
    if (!s.session) s.session = 1;
    bridge_mic_ring_init(&mic_ring);

    channel_tx = dma_claim_unused_channel(true);
    channel_rx = dma_claim_unused_channel(true);
    uart_setup();

    const tusb_rhport_init_t init = {.role = TUSB_ROLE_DEVICE, .speed = TUSB_SPEED_FULL};
    tusb_init(0, &init);

    uint32_t previous = time_us_32();
    last_status = previous - 250000u;

    while (true) {
        uint32_t now = time_us_32();
        uint32_t elapsed = now - previous;
        previous = now;
        if (elapsed > s.loop_max) s.loop_max = elapsed;

        drain_pending_usb_bus_reset();
        rx_poll();
        pump();
        tud_task();

        uint64_t post_now64 = time_us_64();
        uint32_t post_now = (uint32_t)post_now64;

        // Automatically revert to Speaker-Only when PC/Pico2 power is off or Jumper #2 is unplugged (>2s no S2MIC001)
        if (s2mic_mic_alive && (post_now64 - last_s2mic_us64) > 2000000u) {
            s2mic_mic_alive = false;
        }
        if ((g_tx_usb_mic_enabled || desired_usb_mic) && !s2mic_mic_alive) {
            desired_usb_mic = false;
        }

        if (!usb_reenum_active && desired_usb_mic != g_tx_usb_mic_enabled &&
            (!usb_mode_ever_switched || (uint32_t)(post_now - last_usb_mode_change_us) >= 1000000u)) {
            bool next_mic = desired_usb_mic;
            tud_disconnect();
            reset_host_usb(0);
            g_tx_usb_mic_enabled = next_mic;
            usb_reenum_active = true;
            usb_reenum_start_us = time_us_32();
            last_usb_mode_change_us = usb_reenum_start_us;
            usb_mode_ever_switched = true;
            status_dirty = true;
            previous = usb_reenum_start_us;
        } else if (usb_reenum_active && (uint32_t)(post_now - usb_reenum_start_us) >= 350000u) {
            usb_reenum_active = false;
            last_usb_mode_change_us = time_us_32();
            tud_connect();
            status_dirty = true;
        }

        if (tud_mounted() && g_tx_usb_mic_enabled && s.alt_mic && !s.suspended && (uint32_t)(post_now - last_mic_tx_us) > 5000u) {
            uint32_t irq = save_and_disable_interrupts();
            tu_fifo_t *ff = tud_audio_get_ep_in_ff();
            if (s.alt_mic && !s.suspended && (uint32_t)(time_us_32() - last_mic_tx_us) > 5000u &&
                ff != NULL && tu_fifo_count(ff) == 0u) {
                tud_audio_clear_ep_in_ff();
                fill_tx_mic();
                last_mic_tx_us = time_us_32();
                s.mic_recoveries++;
            }
            restore_interrupts(irq);
        }

        if (boot_requested && (uint32_t)(time_us_32() - boot_requested) > 25000u) {
            reset_usb_boot(0, 0);
        }
    }
}
