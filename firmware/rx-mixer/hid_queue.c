// SPDX-License-Identifier: MIT
// Copyright (c) 2026 mugicha_xtx
#include "hid_queue.h"
#include <string.h>

static uint16_t hq_get_u16le(const uint8_t *b) {
    return (uint16_t)b[0] | ((uint16_t)b[1] << 8);
}

static uint32_t hq_get_u32le(const uint8_t *b) {
    return (uint32_t)b[0] | ((uint32_t)b[1] << 8) | ((uint32_t)b[2] << 16) | ((uint32_t)b[3] << 24);
}

static int16_t hq_get_i16le(const uint8_t *b) {
    return (int16_t)hq_get_u16le(b);
}

static float hq_get_f32le(const uint8_t *b) {
    float v;
    memcpy(&v, b, sizeof(v));
    return v;
}

static int32_t hq_clamp_i32(int32_t v, int32_t lo, int32_t hi) {
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

static bool hq_decode_band_12b(const uint8_t in[12], dsp_eq_band_def_t *out_d) {
    dsp_eq_band_def_t d = {
        .type = in[0],
        .enabled = in[1] ? 1u : 0u,
        .reserved = 0u,
        .fc_hz = hq_get_f32le(in + 4),
        .gain_db = (float)hq_get_i16le(in + 2) * 0.01f,
        .q = hq_get_f32le(in + 8)
    };
    if (!dsp_eq_band_def_sanitize(&d)) return false;
    *out_d = d;
    return true;
}

void rx_hid_queue_init(rx_hid_queue_t *q) {
    q->head = 0u;
    q->tail = 0u;
    q->count = 0u;
}

bool rx_hid_queue_push(rx_hid_queue_t *q, const uint8_t payload56[56], uint16_t req_tag) {
    if (q->count >= RX_HID_QUEUE_CAP) return false;
    rx_hid_cmd_t *slot = &q->items[q->tail];
    memcpy(slot->data, payload56, sizeof(slot->data));
    slot->req_tag = req_tag;
    q->tail = (uint8_t)((q->tail + 1u) % RX_HID_QUEUE_CAP);
    q->count++;
    return true;
}

bool rx_hid_queue_pop(rx_hid_queue_t *q, rx_hid_cmd_t *out) {
    if (q->count == 0u) return false;
    *out = q->items[q->head];
    q->head = (uint8_t)((q->head + 1u) % RX_HID_QUEUE_CAP);
    q->count--;
    return true;
}

void rx_hid_ctx_reset_staging(rx_hid_ctx_t *ctx) {
    ctx->staged_mask = 0u;
    ctx->staged_valid = false;
    ctx->staged_tx_id = 0u;
}

// #5: Execute every non-page/non-BOOTSEL HID state mutation strictly in FIFO arrival order so
// immediate RAM writes (0x40/0x41/0x42/0x31 0xff) and Flash-backed commands (0x21/0x30/0x31/0x50/0x51/0x52)
// never reorder relative to each other.
void rx_hid_exec_cmd(rx_hid_ctx_t *ctx, const uint8_t b[56], uint16_t req_tag) {
    dsp_mixer_t *mixer = ctx->mixer;
    pack_profile_store_t *store = ctx->store;

    if (b[0] == 0x20u && b[1] <= 1u) {
        bool on = (b[1] == 1u);
        if (on && ctx->test_tone_last_keepalive_us && ctx->now_us_fn) {
            *ctx->test_tone_last_keepalive_us = ctx->now_us_fn();
        }
        dsp_mixer_set_test_tone(mixer, on);
    } else if (b[0] == 0x21u && b[1] <= 1u) {
        // P1-02: Apply mic-send toggle immediately in RAM without stalling Core 0 on Flash erase;
        // persist explicitly via Save (0x50) while capture is stopped.
        bool en = (b[1] == 1u);
        store->mic_send_enabled = en;
        if (!en) dsp_chat_set_uart_stream_active(mixer, false);
        if (ctx->force_s2mic_hb_now) *ctx->force_s2mic_hb_now = true;
    } else if (b[0] == 0x30u && b[1] < DSP_PROFILE_SLOTS) {
        // P1-02: Switch active profile immediately in RAM with zero Flash erase or capture dropouts.
        rx_hid_ctx_reset_staging(ctx);
        flash_cfg_apply_slot_to_mixer(store, b[1], mixer, false);
    } else if (b[0] == 0x31u) {
        uint8_t slot = (b[1] == 0xffu) ? store->active_slot : b[1];
        if (slot < DSP_PROFILE_SLOTS) {
            char tmp[DSP_PROFILE_NAME_LEN];
            memset(tmp, 0, sizeof(tmp));
            memcpy(tmp, b + 2u, DSP_PROFILE_NAME_LEN - 1u);
            if (b[1] == 0xffu) {
                flash_cfg_sanitize_name(store->live_name, tmp, slot);
            } else {
                static pack_profile_store_t cand_rn;
                uint8_t cur_active_slot = store->active_slot;
                bool cur_mic_send = store->mic_send_enabled;
                uint8_t persisted_slot = (store->saved_active_slot < DSP_PROFILE_SLOTS) ? store->saved_active_slot : 0u;
                cand_rn = *store;
                flash_cfg_sanitize_name(cand_rn.slots[slot].name, tmp, slot);
                cand_rn.slots[slot].crc32 = dsp_crc32((const uint8_t *)&cand_rn.slots[slot], sizeof(pack_profile_t) - 4u);
                if (slot == cur_active_slot) {
                    memcpy(cand_rn.live_name, cand_rn.slots[slot].name, DSP_PROFILE_NAME_LEN);
                }
                // Persist only the slot rename against the already-saved boot header so unsaved RAM
                // slot switches (0x30) or mic-send toggles (0x21) keep their boot_cfg_dirty state.
                cand_rn.active_slot = persisted_slot;
                cand_rn.mic_send_enabled = store->saved_mic_send_enabled;
                bool did_write = false;
                uint32_t t0 = ctx->now_us_fn ? ctx->now_us_fn() : 0u;
                if (flash_cfg_save_store_ex(&cand_rn, &did_write)) {
                    cand_rn.active_slot = cur_active_slot;
                    cand_rn.mic_send_enabled = cur_mic_send;
                    *store = cand_rn;
                    if (ctx->last_save_op_id) *ctx->last_save_op_id = req_tag;
                    if (ctx->flash_saves) (*ctx->flash_saves)++;
                }
                if (did_write && ctx->after_flash_write_fn) {
                    uint32_t stall = ctx->now_us_fn ? (uint32_t)(ctx->now_us_fn() - t0) : 0u;
                    ctx->after_flash_write_fn(stall);
                }
            }
        }
    } else if (b[0] == 0x40u) {
        uint8_t flg = b[1];
        uint32_t irq = 0;
        dsp_lock_irq(&irq);
        dsp_params_t np = mixer->params;
        dsp_unlock_irq(irq);
        np.eq_enabled       = (flg & 1u) != 0u;
        np.eq_target        = ((flg & 2u) != 0u) ? DSP_EQ_TARGET_GAME_ONLY : DSP_EQ_TARGET_ALL;
        np.master_db_x100   = hq_clamp_i32(hq_get_i16le(b + 2),  DSP_MASTER_DB_MIN_X100,   DSP_MASTER_DB_MAX_X100);
        np.game_db_x100     = hq_clamp_i32(hq_get_i16le(b + 4),  DSP_GAME_DB_MIN_X100,     DSP_GAME_DB_MAX_X100);
        np.pc_trim_db_x100  = hq_clamp_i32(hq_get_i16le(b + 6),  DSP_PC_TRIM_DB_MIN_X100,  DSP_PC_TRIM_DB_MAX_X100);
        np.mic_send_db_x100 = hq_clamp_i32(hq_get_i16le(b + 8),  DSP_MIC_SEND_DB_MIN_X100, DSP_MIC_SEND_DB_MAX_X100);
        int32_t pre_db      = hq_clamp_i32(hq_get_i16le(b + 10), DSP_PREAMP_DB_MIN_X100,   DSP_PREAMP_DB_MAX_X100);
        if (flg & 0x80u) {
            np.user_mute_mask = (uint8_t)(b[12] & DSP_MUTE_ALL_MASK);
        }
        dsp_mixer_set_params_and_preamp(mixer, &np, pre_db);
    } else if (b[0] == 0x41u && b[1] < DSP_EQ_BANDS) {
        dsp_eq_band_def_t d;
        if (hq_decode_band_12b(b + 2u, &d)) {
            dsp_eq_set_band_def(&mixer->eq, b[1], &d);
        }
    } else if (b[0] == 0x42u) {
        unsigned start_b = b[1] & 0x0fu;
        unsigned count_b = (b[1] >> 4) & 0x07u;
        bool commit_now = (b[1] & 0x80u) != 0u;
        int16_t pre_db = (int16_t)hq_clamp_i32(hq_get_i16le(b + 2), DSP_PREAMP_DB_MIN_X100, DSP_PREAMP_DB_MAX_X100);
        uint32_t tx_id = hq_get_u32le(b + 52u);

        if (count_b < 1u || count_b > 4u || start_b + count_b > DSP_EQ_BANDS) {
            rx_hid_ctx_reset_staging(ctx);
            return;
        }
        if (start_b == 0u) {
            ctx->staged_valid = true;
            ctx->staged_tx_id = tx_id;
            ctx->staged_preamp_db_x100 = pre_db;
            ctx->staged_mask = 0u;
        } else if (!ctx->staged_valid || ctx->staged_tx_id != tx_id || ctx->staged_preamp_db_x100 != pre_db) {
            rx_hid_ctx_reset_staging(ctx);
            return;
        }
        for (unsigned k = 0; k < count_b; k++) {
            dsp_eq_band_def_t d;
            dsp_svf_coeff_t tmp_c;
            if (!hq_decode_band_12b(b + 4u + k * 12u, &d) || !dsp_compute_svf(&d, &tmp_c)) {
                rx_hid_ctx_reset_staging(ctx);
                return;
            }
            ctx->staged_defs[start_b + k] = d;
            ctx->staged_mask |= (uint16_t)(1u << (start_b + k));
        }
        if (commit_now) {
            if (ctx->staged_valid && ctx->staged_mask == ((1u << DSP_EQ_BANDS) - 1u)) {
                dsp_eq_commit_defs(&mixer->eq, ctx->staged_preamp_db_x100, ctx->staged_defs);
            }
            rx_hid_ctx_reset_staging(ctx);
        }
    } else if (b[0] == 0x50u && b[1] == 0xa5u) {
        if (b[2] >= DSP_PROFILE_SLOTS) return;
        if (b[3] != 0u && b[3] != 1u) return;
        char name_override[DSP_PROFILE_NAME_LEN];
        bool has_name = false;
        if (b[3] == 1u) {
            memset(name_override, 0, sizeof(name_override));
            memcpy(name_override, b + 4u, DSP_PROFILE_NAME_LEN - 1u);
            has_name = (name_override[0] != '\0');
        }
        bool did_write = false;
        uint32_t t0 = ctx->now_us_fn ? ctx->now_us_fn() : 0u;
        if (flash_cfg_save_slot_named_ex(store, b[2], mixer, has_name ? name_override : NULL, &did_write)) {
            if (ctx->last_save_op_id) *ctx->last_save_op_id = req_tag;
            if (ctx->flash_saves) (*ctx->flash_saves)++;
        }
        if (did_write && ctx->after_flash_write_fn) {
            uint32_t stall = ctx->now_us_fn ? (uint32_t)(ctx->now_us_fn() - t0) : 0u;
            ctx->after_flash_write_fn(stall);
        }
    } else if (b[0] == 0x51u && b[1] == 0xa5u) {
        rx_hid_ctx_reset_staging(ctx);
        bool slot_was_dirty = flash_cfg_is_slot_dirty(store, mixer);
        uint8_t target_slot = slot_was_dirty ? store->active_slot : store->saved_active_slot;
        if (target_slot >= DSP_PROFILE_SLOTS) target_slot = 0u;
        if (store->mic_send_enabled != store->saved_mic_send_enabled) {
            store->mic_send_enabled = store->saved_mic_send_enabled;
            if (!store->mic_send_enabled) {
                dsp_chat_set_uart_stream_active(mixer, false);
            }
            if (ctx->force_s2mic_hb_now) *ctx->force_s2mic_hb_now = true;
        }
        flash_cfg_apply_slot_to_mixer(store, target_slot, mixer, false);
    } else if (b[0] == 0x52u && b[1] == 0xa5u && b[2] <= 1u) {
        rx_hid_ctx_reset_staging(ctx);
        if (b[2] == 1u) {
            static pack_profile_store_t cand_rst;
            cand_rst = *store;
            flash_cfg_reset_all_keep_seq(&cand_rst);
            bool did_write = false;
            uint32_t t0 = ctx->now_us_fn ? ctx->now_us_fn() : 0u;
            if (flash_cfg_save_store_ex(&cand_rst, &did_write)) {
                *store = cand_rst;
                if (!store->mic_send_enabled) {
                    dsp_chat_set_uart_stream_active(mixer, false);
                }
                flash_cfg_apply_slot_to_mixer(store, 0u, mixer, false);
                if (ctx->last_save_op_id) *ctx->last_save_op_id = req_tag;
                if (ctx->flash_saves) (*ctx->flash_saves)++;
                if (ctx->force_s2mic_hb_now) *ctx->force_s2mic_hb_now = true;
            }
            if (did_write && ctx->after_flash_write_fn) {
                uint32_t stall = ctx->now_us_fn ? (uint32_t)(ctx->now_us_fn() - t0) : 0u;
                ctx->after_flash_write_fn(stall);
            }
        } else {
            pack_profile_t def_prof;
            flash_cfg_default_profile(&def_prof, store->active_slot);
            memcpy(store->live_name, def_prof.name, DSP_PROFILE_NAME_LEN);
            uint32_t irq = 0;
            dsp_lock_irq(&irq);
            dsp_params_t np = mixer->params;
            dsp_unlock_irq(irq);
            np.master_db_x100 = def_prof.master_db_x100;
            np.game_db_x100 = def_prof.game_db_x100;
            np.pc_trim_db_x100 = def_prof.pc_trim_db_x100;
            np.mic_send_db_x100 = def_prof.mic_send_db_x100;
            np.eq_enabled = false;
            np.eq_target = DSP_EQ_TARGET_ALL;
            dsp_mixer_apply_profile_atomic(mixer, &np, def_prof.preamp_db_x100, def_prof.bands, false);
        }
    } else if (b[0] == 0x53u && b[1] == 0xa5u) {
        uint32_t irq = 0;
        dsp_lock_irq(&irq);
        mixer->clip_count = 0;
        dsp_unlock_irq(irq);
    }
}

unsigned rx_hid_drain_queue(rx_hid_queue_t *q, rx_hid_ctx_t *ctx) {
    unsigned ran = 0u;
    rx_hid_cmd_t cmd;
    while (rx_hid_queue_pop(q, &cmd)) {
        rx_hid_exec_cmd(ctx, cmd.data, cmd.req_tag);
        ran++;
    }
    return ran;
}
