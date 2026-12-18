// SPDX-License-Identifier: MIT
// Copyright (c) 2026 mugicha_xtx
#pragma once
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>

#if defined(PICO_ON_DEVICE) && PICO_ON_DEVICE && !defined(SELFTEST_STANDALONE)
#define DSP_TIME_CRITICAL(fn) __attribute__((noinline, section(".time_critical." #fn))) fn
#define DSP_INLINE_CRITICAL   static inline __attribute__((always_inline))
#else
#define DSP_TIME_CRITICAL(fn) fn
#define DSP_INLINE_CRITICAL   static inline
#endif

enum {
    DSP_EQ_BANDS = 11,
    DSP_EQ_XFADE_SAMPLES = 384, // 8.0 ms linear crossfade at 48 kHz
    DSP_PROFILE_SLOTS = 6,
    DSP_PROFILE_NAME_LEN = 32,

    DSP_RING_CAPACITY = 1024,
    DSP_RING_MASK = DSP_RING_CAPACITY - 1,
    DSP_SW_PRIME = 96,
    DSP_SW_TARGET = 96,
    DSP_SW_HARD_HIGH = 512,
    DSP_SW_PRIME_MAX_BLOCKS = 9, // 9 * 32 frames = 6.0 ms (matches RAW USB 6 ms prime deadline)
    DSP_PC_PRIME = 144,
    DSP_PC_TARGET = 144,
    DSP_PC_HARD_HIGH = 576,
    DSP_PC_STALE_MAX_BLOCKS = 30, // 30 * 32 frames = 20.0 ms stale sub-prime flush
    DSP_CHAT_PRIME = 96,
    DSP_CHAT_TARGET = 96,
    DSP_CHAT_HARD_HIGH = 512,
    DSP_I2S_BLOCK_FRAMES = 32,

    DSP_GAME_DB_MIN_X100 = -2500,
    DSP_GAME_DB_MAX_X100 = 2500,
    DSP_GAME_DB_DEFAULT_X100 = 0,

    DSP_MASTER_DB_MIN_X100 = -8000,
    DSP_MASTER_DB_MAX_X100 = 600,
    DSP_MASTER_DB_DEFAULT_X100 = -4500,

    DSP_PC_TRIM_DB_MIN_X100 = -2500,
    DSP_PC_TRIM_DB_MAX_X100 = 2500,
    DSP_PC_TRIM_DB_DEFAULT_X100 = 0,

    DSP_MIC_SEND_DB_MIN_X100 = -2500,
    DSP_MIC_SEND_DB_MAX_X100 = 2500,
    DSP_MIC_SEND_DB_DEFAULT_X100 = 0,

    DSP_PREAMP_DB_MIN_X100 = -3600,
    DSP_PREAMP_DB_MAX_X100 = 1200,
    DSP_PREAMP_DB_DEFAULT_X100 = 0,

    DSP_EQ_GAIN_DB_MIN_X100 = -3000,
    DSP_EQ_GAIN_DB_MAX_X100 = 2400,

    DSP_WIN_VOL_Q8_MIN = -15360,
    DSP_WIN_VOL_Q8_MAX = 0,

    DSP_MUTE_MASTER   = 1,
    DSP_MUTE_GAME     = 2,
    DSP_MUTE_PC       = 4,
    DSP_MUTE_MIC_SEND = 8,
    DSP_MUTE_ALL_MASK = 15,

    DSP_EQ_FILT_PK  = 0,
    DSP_EQ_FILT_LSC = 1,
    DSP_EQ_FILT_HSC = 2,

    DSP_EQ_TARGET_ALL       = 0,
    DSP_EQ_TARGET_GAME_ONLY = 1,

    DSP_S2MIC_HEADER  = 16,
    DSP_S2MIC_MAX_PCM = 100
};

#define DSP_EQ_PREAMP_MIN_LINEAR 0.01f
#define DSP_EQ_PREAMP_MAX_LINEAR 4.0f
#define DSP_EQ_FC_MIN_HZ 10.0f
#define DSP_EQ_FC_MAX_HZ 23500.0f
#define DSP_EQ_Q_MIN 0.10f
#define DSP_EQ_Q_MAX 20.0f
#define DSP_SVF_SANITY_LIMIT 1.0e30f

typedef struct {
    float b0, b1, b2, a1, a2;
} dsp_biquad_coeff_t;

// Cytomic linear trapezoidal (TPT/ZDF) SVF coefficients: immune to low-Fc float32 cancellation.
typedef struct {
    float a1, a2, a3;
    float m0, m1, m2;
} dsp_svf_coeff_t;

typedef struct {
    float ic1_l, ic2_l, ic1_r, ic2_r;
} dsp_svf_state_t;

typedef struct {
    bool enabled;
    uint8_t count;     // Active non-zero stages in cut/boost-interleaved order (0..DSP_EQ_BANDS)
    uint8_t eq_target; // DSP_EQ_TARGET_ALL or DSP_EQ_TARGET_GAME_ONLY (included in bank equality)
    float pre_gain;    // <= 1.0f applied before stages for intermediate headroom
    float post_gain;   // >= 1.0f applied after stages
    dsp_svf_coeff_t stages[DSP_EQ_BANDS];
} dsp_eq_bank_cfg_t;

typedef struct {
    uint8_t type;    // DSP_EQ_FILT_PK / LSC / HSC
    uint8_t enabled; // 0 or 1
    uint16_t reserved;
    float fc_hz;
    float gain_db;
    float q;
} dsp_eq_band_def_t;

_Static_assert(sizeof(dsp_eq_band_def_t) == 16, "dsp_eq_band_def_t must be 16 bytes");

typedef struct {
    // Core 0 canonical state & staged snapshot (mutated under dsp_lock_irq)
    bool enabled;
    bool snap_immediate;
    int16_t preamp_db_x100;
    float preamp_linear;
    dsp_eq_band_def_t defs[DSP_EQ_BANDS];
    dsp_eq_bank_cfg_t staged_cfg;
    uint32_t staged_gen;

    // Core 1 real-time dual-bank crossfade state (owned exclusively by Core 1 once running)
    dsp_eq_bank_cfg_t cur_cfg;
    dsp_svf_state_t cur_st[DSP_EQ_BANDS];
    dsp_eq_bank_cfg_t next_cfg;
    dsp_svf_state_t next_st[DSP_EQ_BANDS];
    uint32_t active_gen;
    uint32_t next_gen;
    uint16_t xfade_pos; // 0 = steady, 1..DSP_EQ_XFADE_SAMPLES = crossfading cur -> next
    // Paired path snapshots frozen for the duration of each 384-sample crossfade (#1 / P1-01)
    float xf_old_game_out, xf_old_pc_out_l, xf_old_pc_out_r, xf_old_pc_split, xf_old_master_gain;
    float xf_old_pc_eq_out_l, xf_old_pc_eq_out_r, xf_old_pc_bypass_out_l, xf_old_pc_bypass_out_r;
    float xf_old_game_gain, xf_old_pc_gain_l, xf_old_pc_gain_r;
    float xf_new_game_out, xf_new_pc_out_l, xf_new_pc_out_r, xf_new_pc_split, xf_new_master_gain;
    float xf_new_pc_eq_out_l, xf_new_pc_eq_out_r, xf_new_pc_bypass_out_l, xf_new_pc_bypass_out_r;
    float xf_new_game_gain, xf_new_pc_gain_l, xf_new_pc_gain_r;
    bool prev_game_muted;
    bool mute_gate_armed;
    float out_gate;     // Smoothly attenuates/clears EQ resonance tail when all EQ inputs are muted
    float fault_mute;   // Emergency recovery ramp after NaN/Inf/runaway detection
    uint32_t fault_count;
} dsp_eq_t;

typedef struct {
    int32_t game_db_x100;
    int32_t master_db_x100;
    int32_t pc_trim_db_x100;
    int32_t mic_send_db_x100;
    int32_t win_vol_db_x100[3];      // [0]=master, [1]=L, [2]=R in centi-dB
    int32_t chat_win_vol_db_x100[3]; // [0]=master, [1]=L, [2]=R in centi-dB
    uint8_t win_mute_mask;           // bit0=master, bit1=L, bit2=R
    uint8_t chat_win_mute_mask;      // bit0=master, bit1=L, bit2=R
    uint8_t user_mute_mask;          // temporary (not saved): bit0=master, bit1=game, bit2=pc, bit3=mic_send
    bool eq_enabled;
    uint8_t eq_target;               // 0=Switch2+PC, 1=Switch2 Only
} dsp_params_t;

typedef struct {
    uint16_t sw_l, sw_r;
    uint16_t pc_l, pc_r;
    uint16_t chat_in;
    uint16_t out_l, out_r;
} dsp_meters_t;

typedef struct {
    int16_t ring[DSP_RING_CAPACITY];
    uint32_t write, read;
    uint32_t received, consumed, underflows, overflows, high;
    bool usb_active;
    bool uart_stream_active;
    bool primed;
    uint16_t prime_ticks;
    float gain_l, gain_r;
    uint16_t peak_hold;
} dsp_chat_tx_t;

typedef struct {
    // Switch UART audio path -> I2S
    int16_t sw_ring[DSP_RING_CAPACITY][2];
    uint32_t sw_write, sw_read;
    uint32_t sw_underflows, sw_overflows, sw_high, sw_low;
    bool sw_primed, sw_ended, sw_active;
    uint16_t sw_prime_blocks;
    uint32_t sw_fade_in;
    float sw_tail_l, sw_tail_r;

    // PC USB speaker path -> resampled -> I2S
    int16_t pc_ring[DSP_RING_CAPACITY][2];
    uint32_t pc_write, pc_read;
    uint32_t pc_underflows, pc_overflows, pc_high, pc_low;
    bool pc_primed, pc_active;
    uint16_t pc_stale_blocks;
    uint32_t pc_fade_in;
    float pc_tail_l, pc_tail_r;
    uint32_t pc_nonzero_hold; // counts down samples since last non-zero PC audio
    int16_t pc_hist[4][2];
    uint32_t pc_phase_q16;
    uint32_t pc_step_q16;
    float pc_err_lp;

    // Gains (linear + combined-path smoothed to eliminate game*master quadratic overshoot)
    dsp_params_t params;
    float target_game_gain;
    float target_pc_gain_l;
    float target_pc_gain_r;
    float target_master_gain;
    float target_game_out;
    float target_pc_out_l;
    float target_pc_out_r;
    float cur_game_gain;
    float cur_pc_gain_l;
    float cur_pc_gain_r;
    float cur_master_gain;
    float cur_game_out;
    float cur_pc_out_l;
    float cur_pc_out_r;
    float cur_pc_eq_out_l;     // Effective PC -> EQ path gain (directly smoothed to prevent transient amplification)
    float cur_pc_eq_out_r;
    float cur_pc_bypass_out_l; // Effective PC -> Bypass path gain (directly smoothed)
    float cur_pc_bypass_out_r;
    float cur_pc_eq_split; // 1.0f = PC goes through EQ, 0.0f = PC bypasses EQ
    float meter_master_env; // Peak-following master gain envelope for spike-free headroom metering (#4)

    // EQ, meters, and tone test state
    dsp_eq_t eq;
    dsp_chat_tx_t chat;
    dsp_meters_t meters;
    bool test_tone_enabled;
    bool tone_reset_pending; // Core 0 requests; Core 1 clears tone phases
    uint32_t tone_phase_l;
    uint32_t tone_phase_r;
    uint32_t clip_count;
    uint32_t i2s_blocks;
} dsp_mixer_t;

// Critical-section hooks implemented by firmware (hardware spinlock + IRQ mask across Core 0 & Core 1).
void dsp_lock_irq(uint32_t *state_out);
void dsp_unlock_irq(uint32_t state);

uint32_t dsp_crc32(const uint8_t *data, size_t len);
float dsp_db_x100_to_linear(int32_t db_x100);
bool dsp_float_sane(float x);
bool dsp_biquad_stable(const dsp_biquad_coeff_t *c);
bool dsp_svf_stable(const dsp_svf_coeff_t *c);
bool dsp_eq_band_def_sanitize(dsp_eq_band_def_t *d);
void dsp_eq_default_defs(dsp_eq_band_def_t defs[DSP_EQ_BANDS]);
bool dsp_compute_rbj_biquad(const dsp_eq_band_def_t *def, dsp_biquad_coeff_t *out_coeff);
bool dsp_compute_svf(const dsp_eq_band_def_t *def, dsp_svf_coeff_t *out_coeff);

void dsp_eq_init_flat(dsp_eq_t *eq, bool enabled);
void dsp_eq_reset_states(dsp_eq_t *eq);
void dsp_eq_set_preamp_db_x100(dsp_eq_t *eq, int32_t preamp_db_x100);
bool dsp_eq_set_band_def(dsp_eq_t *eq, unsigned band, const dsp_eq_band_def_t *def);
void dsp_eq_commit_defs(dsp_eq_t *eq, int32_t preamp_db_x100, const dsp_eq_band_def_t defs[DSP_EQ_BANDS]);
void dsp_eq_process_stereo(dsp_eq_t *eq, float *l_io, float *r_io);

void dsp_mixer_init(dsp_mixer_t *m);
void dsp_mixer_recompute_gains(dsp_mixer_t *m);
void dsp_mixer_set_params(dsp_mixer_t *m, const dsp_params_t *p);
void dsp_mixer_set_params_and_preamp(dsp_mixer_t *m, const dsp_params_t *p, int32_t preamp_db_x100);
void dsp_mixer_apply_profile_atomic(dsp_mixer_t *m, const dsp_params_t *p,
                                    int32_t preamp_db_x100, const dsp_eq_band_def_t defs[DSP_EQ_BANDS],
                                    bool instant_gains);
void dsp_mixer_reset_usb_host_state(dsp_mixer_t *m);
void dsp_mixer_set_win_mute(dsp_mixer_t *m, uint8_t ch, bool muted);
void dsp_mixer_set_win_vol_q8(dsp_mixer_t *m, uint8_t ch, int16_t vol_q8);
void dsp_mixer_set_chat_win_mute(dsp_mixer_t *m, uint8_t ch, bool muted);
void dsp_mixer_set_chat_win_vol_q8(dsp_mixer_t *m, uint8_t ch, int16_t vol_q8);
void dsp_mixer_set_eq_enabled(dsp_mixer_t *m, bool enabled);
void dsp_mixer_set_test_tone(dsp_mixer_t *m, bool enabled);
void dsp_mixer_read_and_clear_meters(dsp_mixer_t *m, dsp_meters_t *out_meters);

uint32_t dsp_sw_level(const dsp_mixer_t *m);
uint32_t dsp_pc_level(const dsp_mixer_t *m);
uint32_t dsp_chat_level(const dsp_mixer_t *m);

void dsp_sw_flush(dsp_mixer_t *m);
void dsp_sw_mark_ended(dsp_mixer_t *m);
void dsp_sw_set_active(dsp_mixer_t *m, bool on);
void dsp_sw_push_s16le(dsp_mixer_t *m, const uint8_t *pcm, unsigned frames);

void dsp_pc_flush(dsp_mixer_t *m);
void dsp_pc_set_active(dsp_mixer_t *m, bool on);
void dsp_pc_push_s16le(dsp_mixer_t *m, const uint8_t *pcm, unsigned frames);

void dsp_chat_flush(dsp_mixer_t *m);
void dsp_chat_set_usb_active(dsp_mixer_t *m, bool on);
void dsp_chat_set_uart_stream_active(dsp_mixer_t *m, bool on);
void dsp_chat_push_s16le(dsp_mixer_t *m, const uint8_t *pcm, unsigned frames);
unsigned dsp_chat_pop_mono_packet(dsp_mixer_t *m, uint8_t out_pcm[DSP_S2MIC_MAX_PCM]);
unsigned dsp_s2mic_encode(uint8_t out[128], uint8_t type, uint16_t flags, uint16_t seq, const uint8_t *pcm, uint16_t size);

void DSP_TIME_CRITICAL(dsp_render_i2s_block)(dsp_mixer_t *m, int32_t *out_i2s, unsigned frames);
