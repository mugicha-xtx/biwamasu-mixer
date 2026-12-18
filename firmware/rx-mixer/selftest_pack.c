// SPDX-License-Identifier: MIT
// Copyright (c) 2026 mugicha_xtx
#include "selftest_pack.h"

#define CHECK(cond) do { if (!(cond)) return (uint32_t)__LINE__; } while (0)

uint32_t pack_selftest_run(dsp_mixer_t *m, rx_usb_audio_t *mic) {
    // 1. IEEE CRC32 table & polynomial check ("123456789" == 0xCBF43926)
    const uint8_t vec[] = "123456789";
    CHECK(dsp_crc32(vec, 9u) == 0xcbf43926u);

    // 2. On-device RP2350 DCP double + FPv5-SP float gain & TPT SVF stability check
    //    (covers both low-Fc and >18 kHz sin_cos_w0 quadrant branches)
    CHECK(dsp_db_x100_to_linear(-12000) == 0.0f);
    CHECK(dsp_db_x100_to_linear(0) == 1.0f);
    float g_p25 = dsp_db_x100_to_linear(2500);
    CHECK(g_p25 > 17.77f && g_p25 < 17.79f);

    static const dsp_eq_band_def_t boot_defs[3] = {
        { DSP_EQ_FILT_LSC, 1u, 0u, 100.0f,   -12.0f, 0.70710678f },
        { DSP_EQ_FILT_PK,  1u, 0u, 1000.0f,    3.0f, 1.41421356f },
        { DSP_EQ_FILT_HSC, 1u, 0u, 20000.0f,  24.0f, 20.0f       }
    };
    for (unsigned i = 0; i < 3u; i++) {
        dsp_svf_coeff_t sc;
        CHECK(dsp_compute_svf(&boot_defs[i], &sc));
        CHECK(dsp_svf_stable(&sc));
    }

    // 3. Safe boot defaults (-45 dB Master, EQ OFF, bit-exact 1.0x capture) before PAM8908 unmute
    dsp_mixer_init(m);
    rx_usb_init(mic);
    CHECK(!m->params.eq_enabled && !m->eq.enabled);
    CHECK(m->params.master_db_x100 == DSP_MASTER_DB_DEFAULT_X100);
    CHECK(mic->gain_q15_l == 32768u && mic->gain_q15_r == 32768u);
    return 0;
}
