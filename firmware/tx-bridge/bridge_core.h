// SPDX-License-Identifier: MIT
// Copyright (c) 2026 mugicha_xtx
#pragma once
#include <stdint.h>
#include <stdbool.h>
#include <stdatomic.h>

enum {
    BRIDGE_SLOTS = 8,
    BRIDGE_PCM = 192,
    BRIDGE_HEADER = 48,

    // Reverse UART link (Pico2 GP0 TX -> Pico1 GP1 RX): S2MIC001
    BRIDGE_MIC_HEADER = 16,
    BRIDGE_MIC_MAX_PCM = 100, // Up to 50 mono S16LE samples
    BRIDGE_MIC_CAPACITY = 1024,
    BRIDGE_MIC_MASK = BRIDGE_MIC_CAPACITY - 1,
    BRIDGE_MIC_PRIME = 96,
    BRIDGE_MIC_TARGET = 96,
    BRIDGE_MIC_HARD_HIGH = 512,
    BRIDGE_MIC_VOL_Q8_MIN = -15360,
    BRIDGE_MIC_VOL_Q8_MAX = 0,

    // S2MIC001 packet flags (Pico2 -> Pico1)
    BRIDGE_MIC_FLAG_USB_ENABLE = 0x0010u,
    BRIDGE_MIC_FLAG_CFG_VALID  = 0x0020u,

    // Status bits reported in S2AUD002 status word v[4] bits [15:8]
    BRIDGE_LINK_BIT_RX_OK       = 0x0100u,
    BRIDGE_LINK_BIT_MIC_ACTIVE  = 0x0200u,
    BRIDGE_LINK_BIT_MIC_ENABLED = 0x0400u,

    // RP2350 PL011 UARTDR error bits [11:8]
    BRIDGE_UART_DR_ERR_MASK     = 0x0f00u,
    BRIDGE_UART_DR_FATAL_MASK   = 0x0c00u  // BE (0x0400) | OE (0x0800)
};

typedef struct {
    uint64_t session, index;
    uint32_t seq, us;
    uint16_t size;
    uint8_t pcm[BRIDGE_PCM];
} bridge_pcm_t;

typedef struct {
    bridge_pcm_t slots[BRIDGE_SLOTS];
    atomic_uint write, read;
} bridge_queue_t;

_Static_assert((BRIDGE_SLOTS & (BRIDGE_SLOTS - 1)) == 0, "BRIDGE_SLOTS must be power of two");
_Static_assert((BRIDGE_MIC_CAPACITY & (BRIDGE_MIC_CAPACITY - 1)) == 0, "BRIDGE_MIC_CAPACITY must be power of two");
_Static_assert(ATOMIC_INT_LOCK_FREE == 2 && sizeof(unsigned) == 4, "32-bit lock-free tickets required");
_Static_assert(sizeof(bridge_pcm_t) <= 256, "slot budget");

typedef struct {
    uint16_t flags;
    uint16_t seq;
    uint16_t size;
    uint8_t type;
    const uint8_t *pcm;
} bridge_mic_pkt_t;

typedef void (*bridge_mic_cb_t)(const bridge_mic_pkt_t *pkt, void *ctx);

typedef struct {
    uint8_t bytes[256];
    unsigned used;
    uint32_t audio_pkts, heartbeats, crc_errors, bad_pkts;
    bool locked;
} bridge_mic_parser_t;

typedef struct {
    int16_t samples[BRIDGE_MIC_CAPACITY];
    uint32_t write, read;
    uint32_t received, consumed, underflows, overflows, high, low;
    uint32_t seq_errors;
    uint16_t prime_ticks;
    uint16_t expected_seq;
    int16_t last_sample;
    bool have_seq;
    bool primed, active, ended;
    int16_t vol_q8[2]; // [0]=master, [1]=ch1
    uint8_t mute_mask; // bit0=master, bit1=ch1
    uint16_t gain_q15; // 32768 = unity 0.0 dB
} bridge_mic_ring_t;

unsigned bridge_count(bridge_queue_t *q);
bool bridge_push(bridge_queue_t *q, const bridge_pcm_t *p);
bool bridge_pop(bridge_queue_t *q, bridge_pcm_t *p);
uint32_t bridge_crc(const uint8_t *p, unsigned n);
unsigned bridge_encode(uint8_t out[256], const bridge_pcm_t *p, uint8_t type, uint16_t flags, uint32_t drops, uint32_t bad);
void bridge_put32(uint8_t *p, uint32_t n);

void bridge_mic_parser_reset(bridge_mic_parser_t *s);
void bridge_mic_on_uart_error_unlocked(bridge_mic_parser_t *s, bridge_mic_ring_t *r, uint16_t dr_word);
void bridge_mic_feed(bridge_mic_parser_t *s, const uint8_t *data, unsigned count, bridge_mic_cb_t cb, void *ctx);

void bridge_mic_ring_init(bridge_mic_ring_t *r);
void bridge_mic_ring_flush_unlocked(bridge_mic_ring_t *r);
unsigned bridge_mic_ring_level(const bridge_mic_ring_t *r);
void bridge_mic_ring_note_ctrl_seq_unlocked(bridge_mic_ring_t *r, uint16_t seq, bool is_end);
void bridge_mic_ring_push_seq_unlocked(bridge_mic_ring_t *r, uint16_t seq, const uint8_t *pcm, unsigned size);
void bridge_mic_ring_set_mute_unlocked(bridge_mic_ring_t *r, uint8_t ch, bool muted);
void bridge_mic_ring_set_vol_q8_unlocked(bridge_mic_ring_t *r, uint8_t ch, int16_t vol_q8);
unsigned bridge_mic_ring_packet_unlocked(bridge_mic_ring_t *r, uint8_t out[100], unsigned *real_samples);
