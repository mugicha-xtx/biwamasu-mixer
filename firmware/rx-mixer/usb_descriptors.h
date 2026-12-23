// SPDX-License-Identifier: MIT
// Copyright (c) 2026 mugicha_xtx
#pragma once
#include "usb_ids.h"

enum {
    ITF_NUM_AUDIO_CONTROL       = 0,
    ITF_NUM_AUDIO_STREAMING_SPK = 1,
    ITF_NUM_AUDIO_STREAMING_MIC = 2,
    ITF_NUM_CHAT_CONTROL        = 3,
    ITF_NUM_CHAT_STREAMING_OUT  = 4,
    ITF_NUM_HID                 = 5,
    ITF_NUM_TOTAL               = 6
};

// Function 0 entities (Main Mixer + OBS Raw Capture)
#define UAC2_ENTITY_SPK_CLOCK           0x04
#define UAC2_ENTITY_SPK_INPUT_TERMINAL  0x01
#define UAC2_ENTITY_SPK_FEATURE_UNIT    0x02
#define UAC2_ENTITY_SPK_OUTPUT_TERMINAL 0x03

#define UAC2_ENTITY_MIC_CLOCK           0x14
#define UAC2_ENTITY_MIC_INPUT_TERMINAL  0x11
#define UAC2_ENTITY_MIC_FEATURE_UNIT    0x13
#define UAC2_ENTITY_MIC_OUTPUT_TERMINAL 0x12

// Function 1 entities (PC Mic -> Switch 2 GameChat Send)
#define UAC2_ENTITY_CHAT_CLOCK           0x24
#define UAC2_ENTITY_CHAT_INPUT_TERMINAL  0x21
#define UAC2_ENTITY_CHAT_FEATURE_UNIT    0x22
#define UAC2_ENTITY_CHAT_OUTPUT_TERMINAL 0x23

#define PACK_VID ((uint16_t)USB_VID)
#define PACK_PID ((uint16_t)MIXER_USB_PID)

#define EPNUM_CHAT_INT 0x83

// 9 (Config) + 246 (Func 0 UAC2) + 143 (Func 1 UAC2 + 7B AC Int EP) + 25 (HID) = 423 bytes
#define CONFIG_TOTAL_LEN 423
