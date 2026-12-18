// SPDX-License-Identifier: MIT
// Copyright (c) 2026 mugicha_xtx
#pragma once
#include <stdint.h>
#include <stdbool.h>
#include "dsp_core.h"
#include "flash_cfg.h"

#define RX_HID_QUEUE_CAP 32u

typedef struct {
    uint8_t data[56];
    uint16_t req_tag;
} rx_hid_cmd_t;

typedef struct {
    rx_hid_cmd_t items[RX_HID_QUEUE_CAP];
    uint8_t head;
    uint8_t tail;
    uint8_t count;
} rx_hid_queue_t;

typedef struct {
    dsp_mixer_t *mixer;
    pack_profile_store_t *store;
    uint32_t *flash_saves;
    uint16_t *last_save_op_id;
    bool *force_s2mic_hb_now;
    uint32_t *test_tone_last_keepalive_us;
    uint32_t (*now_us_fn)(void);
    void (*after_flash_write_fn)(uint32_t stall_us);

    dsp_eq_band_def_t staged_defs[DSP_EQ_BANDS];
    int16_t staged_preamp_db_x100;
    uint16_t staged_mask;
    uint32_t staged_tx_id;
    bool staged_valid;
} rx_hid_ctx_t;

void rx_hid_queue_init(rx_hid_queue_t *q);
bool rx_hid_queue_push(rx_hid_queue_t *q, const uint8_t payload56[56], uint16_t req_tag);
bool rx_hid_queue_pop(rx_hid_queue_t *q, rx_hid_cmd_t *out);
void rx_hid_ctx_reset_staging(rx_hid_ctx_t *ctx);
void rx_hid_exec_cmd(rx_hid_ctx_t *ctx, const uint8_t b[56], uint16_t req_tag);
unsigned rx_hid_drain_queue(rx_hid_queue_t *q, rx_hid_ctx_t *ctx);
