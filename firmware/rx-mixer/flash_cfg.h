// SPDX-License-Identifier: MIT
// Copyright (c) 2026 mugicha_xtx
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include "dsp_core.h"

typedef struct {
    char name[DSP_PROFILE_NAME_LEN];
    int16_t master_db_x100;
    int16_t game_db_x100;
    int16_t pc_trim_db_x100;
    int16_t mic_send_db_x100;
    int16_t preamp_db_x100;
    uint8_t eq_enabled;
    uint8_t eq_target;
    dsp_eq_band_def_t bands[DSP_EQ_BANDS];
    uint8_t reserved[32];
    uint32_t crc32;
} pack_profile_t;

_Static_assert(sizeof(pack_profile_t) == 256, "pack_profile_t must fit one 256-byte flash page");

typedef struct {
    uint8_t active_slot;
    bool mic_send_enabled;
    uint8_t saved_active_slot;     // Last persisted active slot in Flash (P1-02 RAM/Flash separation)
    bool saved_mic_send_enabled;   // Last persisted mic_send_enabled in Flash
    bool flash_loaded;
    uint8_t next_sector_idx; // 0 = 0x3FD000, 1 = 0x3FE000
    uint32_t seq;
    char live_name[DSP_PROFILE_NAME_LEN];
    pack_profile_t slots[DSP_PROFILE_SLOTS];
} pack_profile_store_t;

void flash_cfg_sanitize_name(char dst[DSP_PROFILE_NAME_LEN], const char *src, unsigned fallback_idx);
void flash_cfg_init_defaults(pack_profile_store_t *store);
void flash_cfg_reset_all_keep_seq(pack_profile_store_t *store);
void flash_cfg_default_profile(pack_profile_t *out_prof, unsigned slot_idx);
bool flash_cfg_load_store(pack_profile_store_t *store, dsp_mixer_t *mixer);
void flash_cfg_apply_slot_to_mixer(pack_profile_store_t *store, uint8_t slot, dsp_mixer_t *mixer, bool instant_gains);
void flash_cfg_capture_from_mixer(const pack_profile_store_t *store, const dsp_mixer_t *mixer, pack_profile_t *out_prof);
bool flash_cfg_is_dirty(const pack_profile_store_t *store, const dsp_mixer_t *mixer);
bool flash_cfg_save_slot(pack_profile_store_t *store, uint8_t slot, const dsp_mixer_t *mixer);
// name_override: NULL/empty keeps the destination slot's own name (or live_name when saving the active slot).
// Rejects slot >= DSP_PROFILE_SLOTS (returns false without modifying store or Flash).
bool flash_cfg_save_slot_named(pack_profile_store_t *store, uint8_t slot, const dsp_mixer_t *mixer, const char *name_override);
bool flash_cfg_save_slot_named_ex(pack_profile_store_t *store, uint8_t slot, const dsp_mixer_t *mixer,
                                  const char *name_override, bool *out_did_write);
bool flash_cfg_save_store(pack_profile_store_t *store);
bool flash_cfg_save_store_ex(pack_profile_store_t *store, bool *out_did_write);
