// SPDX-License-Identifier: MIT
// Copyright (c) 2026 mugicha_xtx
#pragma once
#include <stdint.h>
#include "dsp_core.h"
#include "rx_usb.h"

// Minimal boot-time hardware math & safe-default check (RP2350 DCP double, TPT SVF, CRC32).
// Allocates zero static scratch buffers; returns 0 on success or the failing line number.
uint32_t pack_selftest_run(dsp_mixer_t *m, rx_usb_audio_t *mic);
