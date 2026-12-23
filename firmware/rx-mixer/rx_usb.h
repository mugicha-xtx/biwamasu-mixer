// SPDX-License-Identifier: MIT
// Copyright (c) 2026 mugicha_xtx
#pragma once
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include "dsp_core.h"

enum {
    RX_CAPACITY = 2048,
    RX_PRIME = 144,
    RX_TARGET = 144,
    RX_HARD_HIGH = 640
};

typedef struct {
    uint8_t bytes[512];
    unsigned used;
    uint32_t audio, status, crc, bad, discarded, startup_bytes, startup_bad;
    bool locked;
} rx_parser_t;

typedef struct {
    uint64_t session, index;
    uint32_t seq, us, drops, bad;
    uint16_t flags, size;
    uint8_t type;
    const uint8_t *pcm;
} rx_packet_t;

typedef void (*rx_handler_t)(const rx_packet_t *, void *);

typedef struct {
    uint8_t pcm[RX_CAPACITY][4];
    uint32_t write, read, received, consumed, discarded, overflow, underflow, reprimes;
    uint32_t missing, duplicates, sequence_errors, sessions, source_errors, tail_missing;
    uint64_t session, expected;
    uint32_t expected_seq;
    uint32_t high, low, small, normal, large;
    uint32_t prime_ticks, partial_packets;
    bool have, primed, active, ended;
    int16_t vol_q8[3];   // [0]=master, [1]=L, [2]=R in 1/256 dB, [-15360..0] (-60..0 dB)
    uint8_t mute_mask;   // bit0=master, bit1=L, bit2=R
    uint16_t gain_q15_l; // 32768 = bit-exact 1.0x pass-through
    uint16_t gain_q15_r; // 32768 = bit-exact 1.0x pass-through
} rx_usb_audio_t;

void rx_parser_reset(rx_parser_t *s);
void rx_feed(rx_parser_t *s, const uint8_t *data, unsigned count, rx_handler_t cb, void *ctx);

unsigned rx_usb_level(const rx_usb_audio_t *a);
void rx_usb_init(rx_usb_audio_t *a);
void rx_usb_flush(rx_usb_audio_t *a);
void rx_usb_set_active(rx_usb_audio_t *a, bool on);
void rx_usb_mark_ended(rx_usb_audio_t *a);
void rx_usb_set_mute(rx_usb_audio_t *a, uint8_t ch, bool muted);
void rx_usb_set_vol_q8(rx_usb_audio_t *a, uint8_t ch, int16_t vol_q8);

// Routes a validated UART packet to both raw USB capture (OBS) and Switch I2S playback.
void rx_route_packet(rx_usb_audio_t *mic, dsp_mixer_t *mixer, const rx_packet_t *p);

// Produces a legal 47/48/49-frame USB IN packet, zero-padding only trailing silence.
unsigned rx_usb_take(rx_usb_audio_t *a, uint8_t out[196]);
unsigned rx_usb_packet(rx_usb_audio_t *a, uint8_t out[196], unsigned *real_frames);

// UAC2 Output Terminal Connector Control + AC Interrupt EP state machine.
typedef struct {
    bool reported_en;
    bool notify_pending;
    volatile bool ep_armed;
} rx_uac2_jack_t;

void rx_uac2_jack_init(rx_uac2_jack_t *j, bool cur_en);
void rx_uac2_jack_on_bus_reset_isr(rx_uac2_jack_t *j);
void rx_uac2_jack_on_reset(rx_uac2_jack_t *j, bool cur_en);
void rx_uac2_jack_on_mount(rx_uac2_jack_t *j, bool cur_en, bool bus_reset_pending);
void rx_uac2_jack_on_resume(rx_uac2_jack_t *j, bool cur_en);
void rx_uac2_jack_encode_cluster(bool connected, uint8_t out_cluster6[6]);
bool rx_uac2_jack_poll(rx_uac2_jack_t *j, bool cur_en, bool hw_ep_ready,
                       bool (*write_fn)(void *ctx), void *write_ctx);
