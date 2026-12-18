// SPDX-License-Identifier: MIT
// Copyright (c) 2026 mugicha_xtx
#include "bridge_core.h"
#include <string.h>

static uint16_t get_u16le(const uint8_t *p) {
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static uint32_t get_u32le(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void put_u16le(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

unsigned bridge_count(bridge_queue_t *q) {
    return atomic_load_explicit(&q->write, memory_order_acquire) -
           atomic_load_explicit(&q->read, memory_order_acquire);
}

bool bridge_push(bridge_queue_t *q, const bridge_pcm_t *p) {
    unsigned w = atomic_load_explicit(&q->write, memory_order_relaxed);
    if (w - atomic_load_explicit(&q->read, memory_order_acquire) == BRIDGE_SLOTS) return false;
    q->slots[w % BRIDGE_SLOTS] = *p;
    atomic_store_explicit(&q->write, w + 1, memory_order_release);
    return true;
}

bool bridge_pop(bridge_queue_t *q, bridge_pcm_t *p) {
    unsigned r = atomic_load_explicit(&q->read, memory_order_relaxed);
    if (r == atomic_load_explicit(&q->write, memory_order_acquire)) return false;
    *p = q->slots[r % BRIDGE_SLOTS];
    atomic_store_explicit(&q->read, r + 1, memory_order_release);
    return true;
}

void bridge_put32(uint8_t *p, uint32_t n) {
    for (unsigned i = 0; i < 4; i++) p[i] = (uint8_t)(n >> (8 * i));
}

static void put64(uint8_t *p, uint64_t n) {
    bridge_put32(p, (uint32_t)n);
    bridge_put32(p + 4, (uint32_t)(n >> 32));
}

uint32_t bridge_crc(const uint8_t *p, unsigned n) {
    uint32_t c = 0xffffffffu;
    while (n--) {
        c ^= *p++;
        for (unsigned i = 0; i < 8; i++) {
            c = (c >> 1) ^ (0xedb88320u & (0u - (c & 1u)));
        }
    }
    return c ^ 0xffffffffu;
}

unsigned bridge_encode(uint8_t out[256], const bridge_pcm_t *p, uint8_t type, uint16_t flags, uint32_t drops, uint32_t bad) {
    uint16_t sz = p->size > BRIDGE_PCM ? (uint16_t)BRIDGE_PCM : p->size;
    memset(out, 0, BRIDGE_HEADER);
    memcpy(out, "S2AUD002", 8);
    out[8] = 2;
    out[9] = type;
    out[10] = (uint8_t)flags;
    out[11] = (uint8_t)(flags >> 8);
    put64(out + 12, p->session);
    bridge_put32(out + 20, p->seq);
    put64(out + 24, p->index);
    bridge_put32(out + 32, p->us);
    out[36] = (uint8_t)sz;
    out[37] = (uint8_t)(sz >> 8);
    out[38] = (uint8_t)(type == 1 ? sz / 4 : 0);
    bridge_put32(out + 40, drops);
    bridge_put32(out + 44, bad);
    memcpy(out + BRIDGE_HEADER, p->pcm, sz);
    bridge_put32(out + BRIDGE_HEADER + sz, bridge_crc(out, BRIDGE_HEADER + sz));
    return (BRIDGE_HEADER + 4) + sz;
}

unsigned bridge_mic_encode(uint8_t out[128], uint8_t type, uint16_t flags, uint16_t seq, const uint8_t *pcm, uint16_t size) {
    if (size > BRIDGE_MIC_MAX_PCM) size = BRIDGE_MIC_MAX_PCM;
    memcpy(out, "S2MIC001", 8);
    out[8] = 1u;
    out[9] = type;
    put_u16le(out + 10, flags);
    put_u16le(out + 12, seq);
    put_u16le(out + 14, size);
    if (size && pcm) {
        memcpy(out + BRIDGE_MIC_HEADER, pcm, size);
    }
    uint32_t crc = bridge_crc(out, BRIDGE_MIC_HEADER + size);
    bridge_put32(out + BRIDGE_MIC_HEADER + size, crc);
    return BRIDGE_MIC_HEADER + size + 4u;
}

static void mic_discard(bridge_mic_parser_t *s, unsigned n) {
    s->used -= n;
    memmove(s->bytes, s->bytes + n, s->used);
}

void bridge_mic_parser_reset(bridge_mic_parser_t *s) {
    s->used = 0;
    s->locked = false;
}

void bridge_mic_feed(bridge_mic_parser_t *s, const uint8_t *data, unsigned count, bridge_mic_cb_t cb, void *ctx) {
    while (count--) {
        if (s->used == sizeof(s->bytes)) mic_discard(s, 1u);
        s->bytes[s->used++] = *data++;
        while (s->used >= 8u) {
            uint8_t *b = s->bytes;
            if (memcmp(b, "S2MIC001", 8) != 0) {
                mic_discard(s, 1u);
                continue;
            }
            if (s->used < BRIDGE_MIC_HEADER) break;
            uint8_t ver = b[8];
            uint8_t type = b[9];
            uint16_t flags = get_u16le(b + 10);
            uint16_t seq = get_u16le(b + 12);
            uint16_t len = get_u16le(b + 14);
            const uint16_t valid_flags = 3u | BRIDGE_MIC_FLAG_USB_ENABLE | BRIDGE_MIC_FLAG_CFG_VALID;
            bool ok = (ver == 1u) && ((flags & ~valid_flags) == 0u) &&
                      ((type == 1u && len >= 2u && len <= BRIDGE_MIC_MAX_PCM && (len & 1u) == 0u) ||
                       (type == 2u && len == 0u));
            if (!ok) {
                if (s->locked) s->bad_pkts++;
                mic_discard(s, 1u);
                continue;
            }
            unsigned total = BRIDGE_MIC_HEADER + (unsigned)len + 4u;
            if (s->used < total) break;
            if (bridge_crc(b, BRIDGE_MIC_HEADER + len) != get_u32le(b + BRIDGE_MIC_HEADER + len)) {
                if (s->locked) s->crc_errors++;
                mic_discard(s, 1u);
                continue;
            }
            s->locked = true;
            if (type == 1u) s->audio_pkts++;
            else s->heartbeats++;
            bridge_mic_pkt_t pkt = {
                .flags = flags,
                .seq = seq,
                .size = len,
                .type = type,
                .pcm = b + BRIDGE_MIC_HEADER
            };
            if (cb) cb(&pkt, ctx);
            mic_discard(s, total);
        }
    }
}

// Pure integer/double Taylor 10^(q8_db / (20 * 256)) -> Q15 [0..32768] without <math.h>
static uint16_t q8_db_to_q15(int32_t total_q8) {
    if (total_q8 <= BRIDGE_MIC_VOL_Q8_MIN) return 0u;
    if (total_q8 >= BRIDGE_MIC_VOL_Q8_MAX) return 32768u;
    // x = total_q8 * log2(10) / (20 * 256) = total_q8 * 0.000648814081032688
    const double x = (double)total_q8 * 0.000648814081032688;
    int32_t n = (int32_t)x;
    if ((double)n > x) n--;
    const double f = x - (double)n;
    const double u = f * 0.6931471805599453;
    double poly = 1.0 + u / 6.0;
    poly = 1.0 + u * poly / 5.0;
    poly = 1.0 + u * poly / 4.0;
    poly = 1.0 + u * poly / 3.0;
    poly = 1.0 + u * poly / 2.0;
    poly = 1.0 + u * poly;
    double pow2 = (n >= 0) ? (double)(1u << (unsigned)n) : (1.0 / (double)(1u << (unsigned)(-n)));
    uint32_t q = (uint32_t)(poly * pow2 * 32768.0 + 0.5);
    return (uint16_t)(q > 32768u ? 32768u : q);
}

static void mic_recompute_gain(bridge_mic_ring_t *r) {
    if ((r->mute_mask & 3u) != 0u) {
        r->gain_q15 = 0u;
        return;
    }
    int32_t total_q8 = (int32_t)r->vol_q8[0] + (int32_t)r->vol_q8[1];
    r->gain_q15 = q8_db_to_q15(total_q8);
}

void bridge_mic_ring_init(bridge_mic_ring_t *r) {
    memset(r, 0, sizeof(*r));
    r->low = BRIDGE_MIC_CAPACITY;
    r->gain_q15 = 32768u;
}

unsigned bridge_mic_ring_level(const bridge_mic_ring_t *r) {
    return r->write - r->read;
}

void bridge_mic_ring_flush_unlocked(bridge_mic_ring_t *r) {
    r->read = r->write;
    r->primed = false;
    r->ended = false;
    r->have_seq = false;
    r->last_sample = 0;
    r->prime_ticks = 0;
    r->low = BRIDGE_MIC_CAPACITY;
}

static void mic_push_conceal_samples_unlocked(bridge_mic_ring_t *r, unsigned count) {
    if (!count || !r->active) return;
    unsigned lvl = bridge_mic_ring_level(r);
    if (lvl + count > BRIDGE_MIC_HARD_HIGH) {
        r->overflows++;
        bridge_mic_ring_flush_unlocked(r);
        return;
    }
    int16_t tail = r->last_sample;
    uint32_t w = r->write;
    for (unsigned i = 0; i < count; i++) {
        tail = (int16_t)((tail * 7) / 8);
        r->samples[(w + i) & BRIDGE_MIC_MASK] = tail;
    }
    r->last_sample = tail;
    r->write = w + count;
    r->received += count;
    lvl = bridge_mic_ring_level(r);
    if (lvl > r->high) r->high = lvl;
}

void bridge_mic_ring_push_unlocked(bridge_mic_ring_t *r, const uint8_t *pcm, unsigned size) {
    unsigned samples = size / 2u;
    if (!samples || !r->active) return;
    r->ended = false;
    unsigned lvl = bridge_mic_ring_level(r);
    if (lvl + samples > BRIDGE_MIC_HARD_HIGH) {
        r->overflows++;
        bridge_mic_ring_flush_unlocked(r);
    }
    uint32_t w = r->write;
    int16_t last = 0;
    for (unsigned i = 0; i < samples; i++) {
        last = (int16_t)get_u16le(pcm + i * 2u);
        r->samples[(w + i) & BRIDGE_MIC_MASK] = last;
    }
    r->last_sample = last;
    r->write = w + samples;
    r->received += samples;
    lvl = bridge_mic_ring_level(r);
    if (lvl > r->high) r->high = lvl;
}

// #8: Validate control-frame sequence numbers against active stream before advancing expected_seq.
void bridge_mic_ring_note_ctrl_seq_unlocked(bridge_mic_ring_t *r, uint16_t seq, bool is_end) {
    if (r->have_seq) {
        uint16_t diff = (uint16_t)(seq - r->expected_seq);
        if (diff >= 0x8000u) {
            return; // Stale or duplicate control frame: never rewind expected_seq or terminate active stream.
        }
        if (is_end) {
            r->expected_seq = (uint16_t)(seq + 1u);
            r->ended = true;
            r->have_seq = false;
            return;
        }
        if (diff <= 4u) {
            r->expected_seq = (uint16_t)(seq + 1u);
        }
        return;
    }
    r->expected_seq = (uint16_t)(seq + 1u);
    if (is_end) {
        r->ended = true;
    }
}

// M-02: Validate reverse-mic S2MIC001 sequence numbers and conceal short packet loss with smooth decay
// instead of stitching audio directly across a missing packet gap.
void bridge_mic_ring_push_seq_unlocked(bridge_mic_ring_t *r, uint16_t seq, const uint8_t *pcm, unsigned size) {
    unsigned samples = size / 2u;
    if (!samples || !r->active) return;
    if (r->have_seq) {
        uint16_t diff = (uint16_t)(seq - r->expected_seq);
        if (diff >= 0x8000u) {
            r->seq_errors++;
            return; // Duplicate or reordered old packet
        }
        if (diff > 4u) {
            r->seq_errors++;
            bridge_mic_ring_flush_unlocked(r);
        } else if (diff >= 1u) {
            r->seq_errors++;
            mic_push_conceal_samples_unlocked(r, (unsigned)diff * 48u);
        }
    }
    r->expected_seq = (uint16_t)(seq + 1u);
    r->have_seq = true;
    bridge_mic_ring_push_unlocked(r, pcm, size);
}

void bridge_mic_ring_set_mute_unlocked(bridge_mic_ring_t *r, uint8_t ch, bool muted) {
    if (ch > 1u) return;
    if (muted) r->mute_mask |= (uint8_t)(1u << ch);
    else r->mute_mask &= (uint8_t)~(1u << ch);
    mic_recompute_gain(r);
}

void bridge_mic_ring_set_vol_q8_unlocked(bridge_mic_ring_t *r, uint8_t ch, int16_t vol_q8) {
    if (ch > 1u) return;
    if (vol_q8 < BRIDGE_MIC_VOL_Q8_MIN) vol_q8 = BRIDGE_MIC_VOL_Q8_MIN;
    if (vol_q8 > BRIDGE_MIC_VOL_Q8_MAX) vol_q8 = BRIDGE_MIC_VOL_Q8_MAX;
    r->vol_q8[ch] = vol_q8;
    mic_recompute_gain(r);
}

unsigned bridge_mic_ring_packet_unlocked(bridge_mic_ring_t *r, uint8_t out[100], unsigned *real_samples) {
    unsigned lvl = bridge_mic_ring_level(r);
    unsigned real = 0;
    if (r->active) {
        if (!r->primed) {
            if (lvl >= BRIDGE_MIC_PRIME || (lvl > 0u && r->ended)) {
                r->primed = true;
                r->prime_ticks = 0;
            } else if (lvl > 0u && ++r->prime_ticks >= 6u) {
                r->primed = true;
                r->prime_ticks = 0;
            }
        }
        if (r->primed) {
            unsigned want = (lvl > BRIDGE_MIC_TARGET + 32u) ? 49u :
                            (lvl < BRIDGE_MIC_TARGET - 32u) ? 47u : 48u;
            unsigned take = lvl < want ? lvl : want;
            if (take == 0u) {
                if (!r->ended) r->underflows++;
                bridge_mic_ring_flush_unlocked(r);
            } else {
                if (take < want && !r->ended) r->underflows++;
                uint16_t g = r->gain_q15;
                uint32_t rd = r->read;
                if (g == 32768u) {
                    for (unsigned i = 0; i < take; i++) {
                        put_u16le(out + i * 2u, (uint16_t)r->samples[(rd + i) & BRIDGE_MIC_MASK]);
                    }
                } else if (g == 0u) {
                    memset(out, 0, take * 2u);
                } else {
                    for (unsigned i = 0; i < take; i++) {
                        int32_t s = r->samples[(rd + i) & BRIDGE_MIC_MASK];
                        s = (s * (int32_t)g + 16384) >> 15;
                        put_u16le(out + i * 2u, (uint16_t)(int16_t)s);
                    }
                }
                r->read = rd + take;
                r->consumed += take;
                real = take;
                unsigned rem = bridge_mic_ring_level(r);
                if (rem < r->low) r->low = rem;
                // Stay primed after a normal take so a truly empty ring is counted as an underflow next time.
                if (rem == 0u && (r->ended || take < want)) r->primed = false;
            }
        }
    }
    unsigned total = real;
    if (total < 47u) {
        total = 48u;
        memset(out + real * 2u, 0, (total - real) * 2u);
    }
    if (real_samples) *real_samples = real;
    return total;
}
