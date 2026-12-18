// SPDX-License-Identifier: MIT
// Copyright (c) 2026 mugicha_xtx
#include "flash_cfg.h"
#include <string.h>
#include "pico/stdlib.h"
#include "hardware/flash.h"
#include "hardware/sync.h"
#include "hardware/regs/addressmap.h"

#define JOURNAL_MAGIC   0x32503253u // "S2P2"
#define JOURNAL_VERSION 4u

// Pico SDK's RP2350-E10 UF2 block writes 0x10FFFF00, wrapping modulo 4 MB onto 0x3FF000.
// Use sectors -3 (0x3FD000) and -2 (0x3FE000) for power-loss-safe A/B journaling so UF2
// firmware updates never touch onboard profiles.
#define SECTOR_A_OFFSET ((uint32_t)(PICO_FLASH_SIZE_BYTES - (3u * FLASH_SECTOR_SIZE)))
#define SECTOR_B_OFFSET ((uint32_t)(PICO_FLASH_SIZE_BYTES - (2u * FLASH_SECTOR_SIZE)))
#define JOURNAL_PAGES   (1u + DSP_PROFILE_SLOTS) // 1 header page + 6 profile pages = 1,792 bytes

typedef struct {
    uint32_t magic;
    uint32_t version;
    uint32_t seq;
    uint8_t active_slot;
    uint8_t slot_valid_mask;
    uint8_t mic_send_enabled;
    uint8_t reserved8;
    uint32_t slot_crcs[DSP_PROFILE_SLOTS];
    uint8_t pad[212];
    uint32_t crc32;
} pack_journal_hdr_t;

_Static_assert(sizeof(pack_journal_hdr_t) == FLASH_PAGE_SIZE, "pack_journal_hdr_t must be 256 bytes");

// Returns the byte length of one valid printable UTF-8 sequence at s (0 = invalid/control/truncated).
static unsigned utf8_valid_seq_len(const uint8_t *s, unsigned avail) {
    uint8_t c = s[0];
    if (c < 0x20u || c == 0x7fu) return 0u;
    if (c < 0x80u) return 1u;
    unsigned need;
    uint32_t cp;
    if (c >= 0xc2u && c <= 0xdfu) { need = 2u; cp = c & 0x1fu; }
    else if (c >= 0xe0u && c <= 0xefu) { need = 3u; cp = c & 0x0fu; }
    else if (c >= 0xf0u && c <= 0xf4u) { need = 4u; cp = c & 0x07u; }
    else return 0u;
    if (avail < need) return 0u;
    for (unsigned i = 1; i < need; i++) {
        if ((s[i] & 0xc0u) != 0x80u) return 0u;
        cp = (cp << 6) | (s[i] & 0x3fu);
    }
    if (need == 3u && cp < 0x800u) return 0u;
    if (need == 4u && (cp < 0x10000u || cp > 0x10ffffu)) return 0u;
    if (cp >= 0xd800u && cp <= 0xdfffu) return 0u;
    return need;
}

void flash_cfg_sanitize_name(char dst[DSP_PROFILE_NAME_LEN], const char *src, unsigned fallback_idx) {
    memset(dst, 0, DSP_PROFILE_NAME_LEN);
    if (src && src[0] != '\0') {
        unsigned srclen = 0;
        while (srclen < DSP_PROFILE_NAME_LEN - 1u && src[srclen] != '\0') srclen++;
        unsigned pos = 0;
        while (pos < srclen) {
            unsigned n = utf8_valid_seq_len((const uint8_t *)src + pos, srclen - pos);
            if (n == 0u) break; // stop at the first invalid/control/truncated sequence
            for (unsigned k = 0; k < n; k++) dst[pos + k] = src[pos + k];
            pos += n;
        }
        if (dst[0] != '\0') return;
    }
    const char prefix[] = "Profile ";
    memcpy(dst, prefix, sizeof(prefix) - 1u);
    dst[sizeof(prefix) - 1u] = (char)('1' + (fallback_idx % DSP_PROFILE_SLOTS));
}

void flash_cfg_default_profile(pack_profile_t *p, unsigned slot_idx) {
    memset(p, 0, sizeof(*p));
    flash_cfg_sanitize_name(p->name, NULL, slot_idx);
    p->master_db_x100 = DSP_MASTER_DB_DEFAULT_X100;
    p->game_db_x100 = DSP_GAME_DB_DEFAULT_X100;
    p->pc_trim_db_x100 = DSP_PC_TRIM_DB_DEFAULT_X100;
    p->mic_send_db_x100 = DSP_MIC_SEND_DB_DEFAULT_X100;
    p->preamp_db_x100 = DSP_PREAMP_DB_DEFAULT_X100;
    p->eq_enabled = 0u;
    p->eq_target = DSP_EQ_TARGET_ALL;
    dsp_eq_default_defs(p->bands);
    p->crc32 = dsp_crc32((const uint8_t *)p, sizeof(*p) - sizeof(uint32_t));
}

static bool profile_valid_and_clean(pack_profile_t *p, unsigned slot_idx) {
    if (p->crc32 != dsp_crc32((const uint8_t *)p, sizeof(*p) - sizeof(uint32_t))) return false;
    if (p->eq_enabled > 1u || p->eq_target > DSP_EQ_TARGET_GAME_ONLY) return false;
    if (p->master_db_x100 < DSP_MASTER_DB_MIN_X100 || p->master_db_x100 > DSP_MASTER_DB_MAX_X100) return false;
    if (p->preamp_db_x100 < DSP_PREAMP_DB_MIN_X100 || p->preamp_db_x100 > DSP_PREAMP_DB_MAX_X100) return false;
    // Accept legacy Flash trim bounds (-60..+25 dB) and clamp in-place to current -25..+25 dB so
    // upgrading firmware preserves existing profiles without leaving them permanently dirty.
    if (p->game_db_x100 < -6000 || p->game_db_x100 > 2500) return false;
    if (p->pc_trim_db_x100 < -6000 || p->pc_trim_db_x100 > 2500) return false;
    if (p->mic_send_db_x100 < -6000 || p->mic_send_db_x100 > 2500) return false;
    bool dirty_fix = false;
    if (p->game_db_x100 < DSP_GAME_DB_MIN_X100) { p->game_db_x100 = DSP_GAME_DB_MIN_X100; dirty_fix = true; }
    else if (p->game_db_x100 > DSP_GAME_DB_MAX_X100) { p->game_db_x100 = DSP_GAME_DB_MAX_X100; dirty_fix = true; }
    if (p->pc_trim_db_x100 < DSP_PC_TRIM_DB_MIN_X100) { p->pc_trim_db_x100 = DSP_PC_TRIM_DB_MIN_X100; dirty_fix = true; }
    else if (p->pc_trim_db_x100 > DSP_PC_TRIM_DB_MAX_X100) { p->pc_trim_db_x100 = DSP_PC_TRIM_DB_MAX_X100; dirty_fix = true; }
    if (p->mic_send_db_x100 < DSP_MIC_SEND_DB_MIN_X100) { p->mic_send_db_x100 = DSP_MIC_SEND_DB_MIN_X100; dirty_fix = true; }
    else if (p->mic_send_db_x100 > DSP_MIC_SEND_DB_MAX_X100) { p->mic_send_db_x100 = DSP_MIC_SEND_DB_MAX_X100; dirty_fix = true; }
    for (unsigned b = 0; b < DSP_EQ_BANDS; b++) {
        dsp_eq_band_def_t d = p->bands[b];
        dsp_svf_coeff_t c;
        if (!dsp_eq_band_def_sanitize(&d) || !dsp_compute_svf(&d, &c)) return false;
        // #10: Write sanitized band back so loaded store matches mixer capture and never stays permanently dirty.
        if (memcmp(&d, &p->bands[b], sizeof(d)) != 0) {
            p->bands[b] = d;
            dirty_fix = true;
        }
    }
    p->name[DSP_PROFILE_NAME_LEN - 1u] = '\0';
    char clean_name[DSP_PROFILE_NAME_LEN];
    flash_cfg_sanitize_name(clean_name, p->name, slot_idx);
    if (memcmp(clean_name, p->name, DSP_PROFILE_NAME_LEN) != 0) {
        memcpy(p->name, clean_name, DSP_PROFILE_NAME_LEN);
        dirty_fix = true;
    }
    if (dirty_fix) {
        p->crc32 = dsp_crc32((const uint8_t *)p, sizeof(*p) - sizeof(uint32_t));
    }
    return true;
}

static bool read_sector_snapshot(uint32_t sector_off, pack_journal_hdr_t *out_hdr, pack_profile_t out_slots[DSP_PROFILE_SLOTS]) {
    const uint8_t *base = (const uint8_t *)(XIP_BASE + sector_off);
    memcpy(out_hdr, base, sizeof(*out_hdr));
    if (out_hdr->magic != JOURNAL_MAGIC || out_hdr->version != JOURNAL_VERSION) return false;
    if (out_hdr->active_slot >= DSP_PROFILE_SLOTS || out_hdr->mic_send_enabled > 1u) return false;
    if (out_hdr->slot_valid_mask != ((1u << DSP_PROFILE_SLOTS) - 1u)) return false;
    if (out_hdr->crc32 != dsp_crc32((const uint8_t *)out_hdr, sizeof(*out_hdr) - sizeof(uint32_t))) return false;

    for (unsigned s = 0; s < DSP_PROFILE_SLOTS; s++) {
        memcpy(&out_slots[s], base + (1u + s) * FLASH_PAGE_SIZE, sizeof(pack_profile_t));
        if (out_slots[s].crc32 != out_hdr->slot_crcs[s]) return false;
        if (!profile_valid_and_clean(&out_slots[s], s)) return false;
    }
    return true;
}

void flash_cfg_init_defaults(pack_profile_store_t *store) {
    memset(store, 0, sizeof(*store));
    store->active_slot = 0u;
    store->mic_send_enabled = false;
    store->saved_active_slot = 0u;
    store->saved_mic_send_enabled = false;
    store->flash_loaded = false;
    store->next_sector_idx = 0u;
    store->seq = 0u;
    for (unsigned s = 0; s < DSP_PROFILE_SLOTS; s++) {
        flash_cfg_default_profile(&store->slots[s], s);
    }
    memcpy(store->live_name, store->slots[0].name, DSP_PROFILE_NAME_LEN);
}

void flash_cfg_reset_all_keep_seq(pack_profile_store_t *store) {
    uint32_t prev_seq = store->seq;
    uint8_t prev_next = store->next_sector_idx;
    bool prev_loaded = store->flash_loaded;
    uint8_t prev_saved_slot = store->saved_active_slot;
    bool prev_saved_mic = store->saved_mic_send_enabled;
    flash_cfg_init_defaults(store);
    store->seq = prev_seq;
    store->next_sector_idx = prev_next;
    store->flash_loaded = prev_loaded;
    store->saved_active_slot = prev_saved_slot;
    store->saved_mic_send_enabled = prev_saved_mic;
}

void flash_cfg_apply_slot_to_mixer(pack_profile_store_t *store, uint8_t slot, dsp_mixer_t *mixer, bool instant_gains) {
    if (slot >= DSP_PROFILE_SLOTS) return;
    store->active_slot = slot;
    const pack_profile_t *prof = &store->slots[slot];
    memcpy(store->live_name, prof->name, DSP_PROFILE_NAME_LEN);

    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    dsp_params_t np = mixer->params;
    dsp_unlock_irq(irq);

    np.master_db_x100 = prof->master_db_x100;
    np.game_db_x100 = prof->game_db_x100;
    np.pc_trim_db_x100 = prof->pc_trim_db_x100;
    np.mic_send_db_x100 = prof->mic_send_db_x100;
    np.eq_enabled = (prof->eq_enabled != 0u);
    np.eq_target = prof->eq_target;
    if (instant_gains) {
        np.user_mute_mask = 0u;
    }

    // Atomically commit params, eq_enabled, preamp, and band defs together (prevents A-03 / A-04).
    dsp_mixer_apply_profile_atomic(mixer, &np, prof->preamp_db_x100, prof->bands, instant_gains);
}

bool flash_cfg_load_store(pack_profile_store_t *store, dsp_mixer_t *mixer) {
    flash_cfg_init_defaults(store);

    pack_journal_hdr_t hdr_a, hdr_b;
    static pack_profile_t slots_a[DSP_PROFILE_SLOTS];
    static pack_profile_t slots_b[DSP_PROFILE_SLOTS];
    bool ok_a = read_sector_snapshot(SECTOR_A_OFFSET, &hdr_a, slots_a);
    bool ok_b = read_sector_snapshot(SECTOR_B_OFFSET, &hdr_b, slots_b);

    if (!ok_a && !ok_b) {
        flash_cfg_apply_slot_to_mixer(store, 0u, mixer, true);
        return false;
    }

    bool pick_b = false;
    if (ok_a && ok_b) {
        pick_b = ((int32_t)(hdr_b.seq - hdr_a.seq) > 0);
    } else {
        pick_b = ok_b;
    }

    if (pick_b) {
        store->active_slot = hdr_b.active_slot;
        store->mic_send_enabled = (hdr_b.mic_send_enabled != 0u);
        store->seq = hdr_b.seq;
        store->next_sector_idx = 0u; // Next write goes to Sector A
        memcpy(store->slots, slots_b, sizeof(store->slots));
    } else {
        store->active_slot = hdr_a.active_slot;
        store->mic_send_enabled = (hdr_a.mic_send_enabled != 0u);
        store->seq = hdr_a.seq;
        store->next_sector_idx = 1u; // Next write goes to Sector B
        memcpy(store->slots, slots_a, sizeof(store->slots));
    }

    store->saved_active_slot = store->active_slot;
    store->saved_mic_send_enabled = store->mic_send_enabled;
    store->flash_loaded = true;
    flash_cfg_apply_slot_to_mixer(store, store->active_slot, mixer, true);
    return true;
}

void flash_cfg_capture_from_mixer(const pack_profile_store_t *store, const dsp_mixer_t *mixer, pack_profile_t *out_prof) {
    pack_profile_t p;
    memset(&p, 0, sizeof(p));
    flash_cfg_sanitize_name(p.name, store->live_name, store->active_slot);

    uint32_t irq = 0;
    dsp_lock_irq(&irq);
    p.master_db_x100 = (int16_t)mixer->params.master_db_x100;
    p.game_db_x100 = (int16_t)mixer->params.game_db_x100;
    p.pc_trim_db_x100 = (int16_t)mixer->params.pc_trim_db_x100;
    p.mic_send_db_x100 = (int16_t)mixer->params.mic_send_db_x100;
    p.preamp_db_x100 = mixer->eq.preamp_db_x100;
    p.eq_enabled = mixer->params.eq_enabled ? 1u : 0u;
    p.eq_target = mixer->params.eq_target;
    memcpy(p.bands, mixer->eq.defs, sizeof(p.bands));
    dsp_unlock_irq(irq);

    for (unsigned b = 0; b < DSP_EQ_BANDS; b++) {
        p.bands[b].reserved = 0u;
    }
    p.crc32 = dsp_crc32((const uint8_t *)&p, sizeof(p) - sizeof(uint32_t));
    *out_prof = p;
}

bool flash_cfg_is_dirty(const pack_profile_store_t *store, const dsp_mixer_t *mixer) {
    if (store->active_slot >= DSP_PROFILE_SLOTS) return false;
    if (store->active_slot != store->saved_active_slot ||
        store->mic_send_enabled != store->saved_mic_send_enabled) {
        return true;
    }
    pack_profile_t cur;
    flash_cfg_capture_from_mixer(store, mixer, &cur);
    return memcmp(&cur, &store->slots[store->active_slot], sizeof(pack_profile_t)) != 0;
}

// Program Pages 1..6 (profiles) first, then Page 0 (journal header) LAST so power loss mid-write
// leaves the header invalid (0xFF) and preserves the alternate sector intact.
// Core 1 runs 100% from SRAM so I2S clocks continue cleanly without clicks/pops during XIP erase.
static void __no_inline_not_in_flash_func(commit_journal_sector)(uint32_t sector_off, const uint8_t *buf) {
    uint32_t irq = save_and_disable_interrupts();
    flash_range_erase(sector_off, FLASH_SECTOR_SIZE);
    flash_range_program(sector_off + FLASH_PAGE_SIZE, buf + FLASH_PAGE_SIZE, DSP_PROFILE_SLOTS * FLASH_PAGE_SIZE);
    flash_range_program(sector_off, buf, FLASH_PAGE_SIZE);
    restore_interrupts(irq);
}

static bool current_flash_matches(const pack_profile_store_t *store, const uint8_t *sector_buf) {
    if (!store->flash_loaded) return false;
    uint32_t cur_off = ((store->next_sector_idx ^ 1u) == 0u) ? SECTOR_A_OFFSET : SECTOR_B_OFFSET;
    const uint8_t *base = (const uint8_t *)(XIP_BASE + cur_off);
    pack_journal_hdr_t existing_hdr;
    memcpy(&existing_hdr, base, sizeof(existing_hdr));
    if (existing_hdr.magic != JOURNAL_MAGIC || existing_hdr.version != JOURNAL_VERSION) return false;
    if (existing_hdr.crc32 != dsp_crc32((const uint8_t *)&existing_hdr, sizeof(existing_hdr) - sizeof(uint32_t))) return false;
    if (existing_hdr.active_slot != store->active_slot) return false;
    if (existing_hdr.mic_send_enabled != (store->mic_send_enabled ? 1u : 0u)) return false;
    if (existing_hdr.slot_valid_mask != ((1u << DSP_PROFILE_SLOTS) - 1u)) return false;
    return memcmp(base + FLASH_PAGE_SIZE, sector_buf + FLASH_PAGE_SIZE, DSP_PROFILE_SLOTS * FLASH_PAGE_SIZE) == 0;
}

bool flash_cfg_save_store_ex(pack_profile_store_t *store, bool *out_did_write) {
    if (out_did_write) *out_did_write = false;
    if (store->active_slot >= DSP_PROFILE_SLOTS) return false;

    static uint8_t sector_buf[JOURNAL_PAGES * FLASH_PAGE_SIZE];
    pack_journal_hdr_t hdr;
    memset(&hdr, 0, sizeof(hdr));
    hdr.magic = JOURNAL_MAGIC;
    hdr.version = JOURNAL_VERSION;
    hdr.seq = store->seq + 1u;
    hdr.active_slot = store->active_slot;
    hdr.slot_valid_mask = (uint8_t)((1u << DSP_PROFILE_SLOTS) - 1u);
    hdr.mic_send_enabled = store->mic_send_enabled ? 1u : 0u;

    for (unsigned s = 0; s < DSP_PROFILE_SLOTS; s++) {
        store->slots[s].crc32 = dsp_crc32((const uint8_t *)&store->slots[s], sizeof(pack_profile_t) - sizeof(uint32_t));
        hdr.slot_crcs[s] = store->slots[s].crc32;
        memcpy(sector_buf + (1u + s) * FLASH_PAGE_SIZE, &store->slots[s], sizeof(pack_profile_t));
    }
    hdr.crc32 = dsp_crc32((const uint8_t *)&hdr, sizeof(hdr) - sizeof(uint32_t));
    memcpy(sector_buf, &hdr, sizeof(hdr));

    // M-01: Skip Flash erase & program when active XIP sector already stores identical content.
    if (current_flash_matches(store, sector_buf)) {
        store->saved_active_slot = store->active_slot;
        store->saved_mic_send_enabled = store->mic_send_enabled;
        return true;
    }

    uint32_t target_off = (store->next_sector_idx == 0u) ? SECTOR_A_OFFSET : SECTOR_B_OFFSET;
    commit_journal_sector(target_off, sector_buf);
    // #7: XIP and Core 0 stalled during erase/program regardless of readback outcome, so notify caller first.
    if (out_did_write) *out_did_write = true;

    // Verify readback from XIP before advancing generation or marking clean
    if (memcmp((const void *)(XIP_BASE + target_off), sector_buf, sizeof(sector_buf)) != 0) {
        return false;
    }

    store->seq = hdr.seq;
    store->next_sector_idx ^= 1u;
    store->saved_active_slot = store->active_slot;
    store->saved_mic_send_enabled = store->mic_send_enabled;
    store->flash_loaded = true;
    return true;
}

bool flash_cfg_save_store(pack_profile_store_t *store) {
    return flash_cfg_save_store_ex(store, NULL);
}

bool flash_cfg_save_slot(pack_profile_store_t *store, uint8_t slot, const dsp_mixer_t *mixer) {
    return flash_cfg_save_slot_named(store, slot, mixer, NULL);
}

bool flash_cfg_save_slot_named_ex(pack_profile_store_t *store, uint8_t slot, const dsp_mixer_t *mixer,
                                  const char *name_override, bool *out_did_write) {
    if (out_did_write) *out_did_write = false;
    // B-07: Reject invalid destination slot rather than falling back to active_slot.
    if (slot >= DSP_PROFILE_SLOTS) return false;
    static pack_profile_store_t cand;
    cand = *store;
    pack_profile_t captured;
    flash_cfg_capture_from_mixer(store, mixer, &captured);
    if (name_override && name_override[0] != '\0') {
        flash_cfg_sanitize_name(captured.name, name_override, slot);
    } else if (slot != store->active_slot) {
        // Copying to another slot must not rename it after the source slot.
        memcpy(captured.name, store->slots[slot].name, DSP_PROFILE_NAME_LEN);
    }
    captured.crc32 = dsp_crc32((const uint8_t *)&captured, sizeof(captured) - sizeof(uint32_t));
    cand.active_slot = slot;
    cand.slots[slot] = captured;
    memcpy(cand.live_name, captured.name, DSP_PROFILE_NAME_LEN);
    if (!flash_cfg_save_store_ex(&cand, out_did_write)) {
        return false;
    }
    *store = cand;
    return true;
}

bool flash_cfg_save_slot_named(pack_profile_store_t *store, uint8_t slot, const dsp_mixer_t *mixer, const char *name_override) {
    return flash_cfg_save_slot_named_ex(store, slot, mixer, name_override, NULL);
}
