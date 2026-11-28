#!/usr/bin/env python3
"""
29-bun-simdutf-scalar-fallback.py -- scalar simdutf fallbacks for pre-SSE4.2 CPUs.

WTF's simdutf is compiled with `-march=nehalem` (bun's release flags), which
registers the WESTMERE (SSE4.2) implementation and compiles the scalar FALLBACK
implementation out (SIMDUTF_CAN_ALWAYS_RUN_WESTMERE forces
SIMDUTF_IMPLEMENTATION_FALLBACK to 0). Runtime CPU-dispatch then finds no
supported implementation on SSE4.1-and-older CPUs -- exactly this port's
no-AVX Mavericks target (Core 2 / Penryn) -- so every simdutf call lands on the
"unsupported" singleton, which returns error_code::OTHER for the *_with_errors
APIs, false for validate_*, and 0 for every length/conversion function. bun's
Rust code trusts those results: first_non_ascii_usize() reads OTHER's count==0
as "non-ASCII at index 0" and spins forever inside
allocate_latin1_into_utf8_with_list, and 0-length results under-allocate
buffers that the converters then write past.

The fix lives entirely in bun's own TU (src/simdutf_sys/bun-simdutf.cpp,
recompiled on every relink): a one-time probe detects the stub and routes every
bun-facing entry point through the self-contained scalar implementations in the
patched file (pure C++, no SIMD intrinsics) that replicate the semantics of the
SSE4.2 westmere implementation -- the fallback that -march=nehalem compiled
out. The scalar base64 decoder pins the runtime-dispatched fast path to
scalar::base64::base64_to_binary_details_impl, which is exactly what westmere
inherits for decode, so error codes, positions, and written bytes match. On
CPUs where a real implementation is active the probe is false and the original
calls run unchanged -- zero overhead.

Idempotent; verifies its own invariants.
"""
import sys
import pathlib

ORIGINAL = r'''#include "wtf/SIMDUTF.h"

typedef struct SIMDUTFResult {
    int error;
    size_t count;
} SIMDUTFResult;

extern "C" {

bool simdutf__validate_utf8(const char* buf, size_t len)
{
    return simdutf::validate_utf8(buf, len);
}

SIMDUTFResult simdutf__validate_utf8_with_errors(const char* buf, size_t len)
{
    auto res = simdutf::validate_utf8_with_errors(buf, len);
    return { res.error, res.count };
}

bool simdutf__validate_ascii(const char* buf, size_t len)
{
    return simdutf::validate_ascii(buf, len);
}

SIMDUTFResult simdutf__validate_ascii_with_errors(const char* buf, size_t len)
{
    auto res = simdutf::validate_ascii_with_errors(buf, len);
    return { res.error, res.count };
}

bool simdutf__validate_utf16le(const char16_t* buf, size_t len)
{
    return simdutf::validate_utf16le(buf, len);
}

SIMDUTFResult
simdutf__convert_utf8_to_utf16le_with_errors(const char* buf, size_t len,
    char16_t* utf16_output)
{
    auto res = simdutf::convert_utf8_to_utf16le_with_errors(buf, len, utf16_output);
    return { res.error, res.count };
}

SIMDUTFResult simdutf__convert_utf16le_to_utf8_with_errors(const char16_t* buf,
    size_t len,
    char* utf8_buffer)
{
    auto res = simdutf::convert_utf16le_to_utf8_with_errors(buf, len, utf8_buffer);
    return { res.error, res.count };
}

size_t simdutf__convert_valid_utf16le_to_utf8(const char16_t* buf, size_t len,
    char* utf8_buffer)
{
    return simdutf::convert_valid_utf16le_to_utf8(buf, len, utf8_buffer);
}

size_t simdutf__utf8_length_from_utf16le(const char16_t* input, size_t length)
{
    return simdutf::utf8_length_from_utf16le(input, length);
}

// Unlike the non-validating variant above, this charges 3 bytes (U+FFFD) per
// unpaired surrogate, matching the replacement encoder's output. `.count` is
// documented to be correct even when `.error` is SURROGATE.
size_t simdutf__utf8_length_from_utf16le_with_replacement(const char16_t* input, size_t length)
{
    return simdutf::utf8_length_from_utf16le_with_replacement(input, length).count;
}

size_t simdutf__utf16_length_from_utf8(const char* input, size_t length)
{
    return simdutf::utf16_length_from_utf8(input, length);
}

size_t simdutf__utf8_length_from_latin1(const char* input, size_t length)
{
    return simdutf::utf8_length_from_latin1(input, length);
}

size_t simdutf__base64_encode(const char* input, size_t length, char* output, int is_urlsafe)
{
    return simdutf::binary_to_base64(input, length, output, is_urlsafe ? simdutf::base64_url : simdutf::base64_default);
}

size_t simdutf__base64_length_from_binary(size_t length, int is_urlsafe)
{
    return simdutf::base64_length_from_binary(length, is_urlsafe ? simdutf::base64_url : simdutf::base64_default);
}

SIMDUTFResult simdutf__base64_decode_from_binary(const char* input, size_t length, char* output, size_t outlen_, int is_urlsafe)
{
    size_t outlen = outlen_;
    auto res = simdutf::base64_to_binary_safe(input, length, output, outlen, is_urlsafe ? simdutf::base64_url : simdutf::base64_default);

    if (res.error == simdutf::error_code::SUCCESS) {
        return { .error = 0, .count = outlen };
    }

    return { .error = res.error, .count = res.count };
}

// Lenient base64 decoding for Node.js Buffer semantics ("base64" and
// "base64url"): both the standard and URL-safe alphabets are accepted,
// whitespace and any other non-alphabet characters are skipped, and decoding
// stops at the first '='. This is simdutf's base64_default_or_url_accept_garbage
// mode combined with loose handling of the final chunk.
SIMDUTFResult simdutf__base64_decode_from_binary_lenient(const char* input, size_t length, char* output, size_t outlen_)
{
    size_t outlen = outlen_;
    auto res = simdutf::base64_to_binary_safe(input, length, output, outlen,
        simdutf::base64_default_or_url_accept_garbage,
        simdutf::last_chunk_handling_options::loose);

    if (res.error == simdutf::error_code::SUCCESS) {
        return { .error = 0, .count = outlen };
    }

    return { .error = res.error, .count = res.count };
}
}

// BoringSSL is built with BORINGSSL_PEM_FAST_PUBLIC_BASE64 (scripts/build/deps/boringssl.ts),
// which routes the base64 of PEM CERTIFICATE / CRL / PUBLIC KEY blocks here instead of through
// its constant-time codec. Private-key PEM never reaches these. Contract: <openssl/pem.h>.
extern "C" int OPENSSL_pem_public_base64_decode(uint8_t* out, size_t* out_len, size_t max_out, const uint8_t* in, size_t in_len)
{
    size_t written = max_out;
    auto res = simdutf::base64_to_binary_safe(reinterpret_cast<const char*>(in), in_len, reinterpret_cast<char*>(out), written, simdutf::base64_default);
    if (res.error != simdutf::error_code::SUCCESS)
        return 0;
    // simdutf tolerates missing '=' padding; PEM (like EVP_DecodeUpdate, OpenSSL and Go) does not.
    size_t padding = 0;
    for (size_t i = in_len; i > 0; i--) {
        uint8_t c = in[i - 1];
        if (c == '=')
            padding++;
        else if (c != '\n' && c != '\r' && c != ' ' && c != '\t' && c != '\f' && c != '\v')
            break;
    }
    if (padding != (3 - written % 3) % 3)
        return 0;
    *out_len = written;
    return 1;
}

extern "C" size_t OPENSSL_pem_public_base64_encode(char* out, size_t max_out, const uint8_t* in, size_t in_len)
{
    constexpr size_t lineLength = 64;
    size_t needed = simdutf::base64_length_from_binary_with_lines(in_len, simdutf::base64_default, lineLength) + 1;
    if (in_len == 0 || needed > max_out)
        return 0;
    size_t written = simdutf::binary_to_base64_with_lines(reinterpret_cast<const char*>(in), in_len, out, lineLength, simdutf::base64_default);
    // EVP_EncodeFinal terminates the last line too.
    out[written++] = '\n';
    return written;
}
'''
NEW = r'''#include "wtf/SIMDUTF.h"

#include <algorithm>
#include <cstdint>

typedef struct SIMDUTFResult {
    int error;
    size_t count;
} SIMDUTFResult;

// ─────────────────────────────────────────────────────────────────────────────
// Scalar fallbacks for CPUs without SSE4.2.
//
// WTF's simdutf is compiled with `-march=nehalem`, which registers the WESTMERE
// (SSE4.2) implementation and compiles the scalar FALLBACK implementation OUT
// (SIMDUTF_CAN_ALWAYS_RUN_WESTMERE forces SIMDUTF_IMPLEMENTATION_FALLBACK to 0).
// Runtime CPU-dispatch then finds no supported implementation on SSE4.1-and-older
// CPUs (Core 2 / Penryn — exactly this port's no-AVX target), so every call
// lands on the "unsupported" singleton, which returns error_code::OTHER for
// the *_with_errors APIs, false for validate_*, and 0 for every length and
// conversion function. bun's Rust code trusts those results: e.g.
// first_non_ascii_usize() reads OTHER's count==0 as "non-ASCII at index 0" and
// spins forever inside allocate_latin1_into_utf8_with_list, and the length
// functions returning 0 under-allocate buffers that the converters then write
// past.
//
// Probe once; when the active implementation is the stub, run every bun-facing
// entry point through the scalar implementations below instead. WebKit's own
// simdutf callers already fall back defensively and need no change.
// ─────────────────────────────────────────────────────────────────────────────

static bool simdutf_is_stub() {
    // A real implementation validates ASCII with SUCCESS; the unsupported
    // singleton reports OTHER unconditionally.
    static const bool stub = [] {
#ifdef BUN_SIMDUTF_HARNESS_FORCE_SCALAR
        return true;
#else
        return simdutf::validate_ascii_with_errors("ascii", 5).error == simdutf::error_code::OTHER;
#endif
    }();
    return stub;
}

namespace {

inline bool is_utf8_continuation(uint8_t b) {
    return (b & 0xC0) == 0x80;
}

inline size_t first_non_ascii_pos(const char* buf, size_t len) {
    for (size_t i = 0; i < len; i++)
        if (static_cast<uint8_t>(buf[i]) >= 0x80)
            return i;
    return len;
}

SIMDUTFResult scalar_validate_ascii_with_errors(const char* buf, size_t len) {
    size_t i = first_non_ascii_pos(buf, len);
    if (i == len)
        return { simdutf::error_code::SUCCESS, len };
    return { simdutf::error_code::TOO_LARGE, i };
}

bool scalar_validate_ascii(const char* buf, size_t len) {
    return first_non_ascii_pos(buf, len) == len;
}

// Strict scalar UTF-8 validation. On error, `.count` is the byte position of
// the offending sequence (simdutf's *_with_errors convention).
//
// Classification matches simdutf exactly:
//   * Continuation validity is checked BEFORE overlong/surrogate/range
//     constraints — a lead not followed by valid continuations is TOO_SHORT at
//     the lead byte (e.g. E0 20 .. is TOO_SHORT, never OVERLONG).
//   * 0xF8..0xFF have >= 5 header bits and are HEADER_BITS.
//   * 0xF0..0xF7 are all four-byte leads (0xC0/0xC1 go through the two-byte
//     path and are OVERLONG only when their continuation is well-formed).
//   * A stray continuation byte at a sequence start is TOO_LONG.
// Decodes one sequence at buf+i on success; otherwise returns the error code.
inline int decode_utf8_sequence(const char* buf, size_t len, size_t i,
                                uint32_t& cp, size_t& seq_len) {
    uint8_t b = static_cast<uint8_t>(buf[i]);
    if (b < 0x80) {
        cp = b;
        seq_len = 1;
        return simdutf::error_code::SUCCESS;
    }
    if (b >= 0xC0 && b <= 0xDF) { // two-byte leads, including C0/C1
        if (i + 1 >= len)
            return simdutf::error_code::TOO_SHORT;
        uint8_t c1 = static_cast<uint8_t>(buf[i + 1]);
        if (!is_utf8_continuation(c1))
            return simdutf::error_code::TOO_SHORT;
        cp = (static_cast<uint32_t>(b & 0x1F) << 6) | (c1 & 0x3F);
        if (cp < 0x80) // overlong C0/C1
            return simdutf::error_code::OVERLONG;
        seq_len = 2;
        return simdutf::error_code::SUCCESS;
    }
    if (b >= 0xE0 && b <= 0xEF) {
        if (i + 2 >= len)
            return simdutf::error_code::TOO_SHORT;
        uint8_t c1 = static_cast<uint8_t>(buf[i + 1]);
        uint8_t c2 = static_cast<uint8_t>(buf[i + 2]);
        if (!is_utf8_continuation(c1) || !is_utf8_continuation(c2))
            return simdutf::error_code::TOO_SHORT;
        cp = (static_cast<uint32_t>(b & 0x0F) << 12)
           | (static_cast<uint32_t>(c1 & 0x3F) << 6) | (c2 & 0x3F);
        if (cp < 0x800)
            return simdutf::error_code::OVERLONG;
        if (cp >= 0xD800 && cp <= 0xDFFF)
            return simdutf::error_code::SURROGATE;
        seq_len = 3;
        return simdutf::error_code::SUCCESS;
    }
    if (b >= 0xF0 && b <= 0xF7) { // four-byte leads, including F5-F7
        if (i + 3 >= len)
            return simdutf::error_code::TOO_SHORT;
        uint8_t c1 = static_cast<uint8_t>(buf[i + 1]);
        uint8_t c2 = static_cast<uint8_t>(buf[i + 2]);
        uint8_t c3 = static_cast<uint8_t>(buf[i + 3]);
        if (!is_utf8_continuation(c1) || !is_utf8_continuation(c2) || !is_utf8_continuation(c3))
            return simdutf::error_code::TOO_SHORT;
        cp = (static_cast<uint32_t>(b & 0x07) << 18)
           | (static_cast<uint32_t>(c1 & 0x3F) << 12)
           | (static_cast<uint32_t>(c2 & 0x3F) << 6) | (c3 & 0x3F);
        if (cp < 0x10000)
            return simdutf::error_code::OVERLONG;
        if (cp > 0x10FFFF)
            return simdutf::error_code::TOO_LARGE;
        seq_len = 4;
        return simdutf::error_code::SUCCESS;
    }
    if (b >= 0xF8)
        return simdutf::error_code::HEADER_BITS;
    return simdutf::error_code::TOO_LONG; // stray continuation 0x80..0xBF
}

SIMDUTFResult scalar_validate_utf8_with_errors(const char* buf, size_t len) {
    size_t i = 0;
    while (i < len) {
        uint32_t cp;
        size_t seq_len;
        int e = decode_utf8_sequence(buf, len, i, cp, seq_len);
        if (e != simdutf::error_code::SUCCESS)
            return { e, i };
        i += seq_len;
    }
    return { simdutf::error_code::SUCCESS, len };
}

bool scalar_validate_utf8(const char* buf, size_t len) {
    return scalar_validate_utf8_with_errors(buf, len).error == simdutf::error_code::SUCCESS;
}

bool scalar_validate_utf16le(const char16_t* input, size_t length) {
    for (size_t i = 0; i < length; i++) {
        uint32_t u = static_cast<uint32_t>(input[i]);
        if (u >= 0xD800 && u <= 0xDBFF) {
            if (i + 1 >= length)
                return false;
            uint32_t l = static_cast<uint32_t>(input[i + 1]);
            if (!(l >= 0xDC00 && l <= 0xDFFF))
                return false;
            i += 1;
        } else if (u >= 0xDC00 && u <= 0xDFFF) {
            return false;
        }
    }
    return true;
}

inline size_t utf8_len_of_codepoint(uint32_t cp) {
    if (cp < 0x80)
        return 1;
    if (cp < 0x800)
        return 2;
    if (cp < 0x10000)
        return 3;
    return 4;
}

inline void emit_utf8_codepoint(char*& out, uint32_t cp) {
    if (cp < 0x80) {
        *out++ = static_cast<char>(cp);
    } else if (cp < 0x800) {
        *out++ = static_cast<char>(0xC0 | (cp >> 6));
        *out++ = static_cast<char>(0x80 | (cp & 0x3F));
    } else if (cp < 0x10000) {
        *out++ = static_cast<char>(0xE0 | (cp >> 12));
        *out++ = static_cast<char>(0x80 | ((cp >> 6) & 0x3F));
        *out++ = static_cast<char>(0x80 | (cp & 0x3F));
    } else {
        *out++ = static_cast<char>(0xF0 | (cp >> 18));
        *out++ = static_cast<char>(0x80 | ((cp >> 12) & 0x3F));
        *out++ = static_cast<char>(0x80 | ((cp >> 6) & 0x3F));
        *out++ = static_cast<char>(0x80 | (cp & 0x3F));
    }
}

size_t scalar_utf8_length_from_utf16le(const char16_t* input, size_t length) {
    size_t out = 0;
    for (size_t i = 0; i < length; i++) {
        uint32_t cp = static_cast<uint32_t>(input[i]);
        if (cp >= 0xD800 && cp <= 0xDBFF) {
            if (i + 1 < length && input[i + 1] >= 0xDC00 && input[i + 1] <= 0xDFFF) {
                cp = 0x10000 + ((cp - 0xD800) << 10) + static_cast<uint32_t>(input[i + 1] - 0xDC00);
                i += 1;
            } else {
                cp = 0xFFFD; // unpaired high surrogate
            }
        } else if (cp >= 0xDC00 && cp <= 0xDFFF) {
            cp = 0xFFFD; // unpaired low surrogate
        }
        out += utf8_len_of_codepoint(cp);
    }
    return out;
}

SIMDUTFResult scalar_utf8_length_from_utf16le_with_replacement(const char16_t* input, size_t length) {
    size_t out = 0;
    int err = simdutf::error_code::SUCCESS;
    for (size_t i = 0; i < length; i++) {
        uint32_t cp = static_cast<uint32_t>(input[i]);
        bool unpaired = false;
        if (cp >= 0xD800 && cp <= 0xDBFF) {
            if (i + 1 < length && input[i + 1] >= 0xDC00 && input[i + 1] <= 0xDFFF) {
                cp = 0x10000 + ((cp - 0xD800) << 10) + static_cast<uint32_t>(input[i + 1] - 0xDC00);
                i += 1;
            } else {
                unpaired = true;
            }
        } else if (cp >= 0xDC00 && cp <= 0xDFFF) {
            unpaired = true;
        }
        if (unpaired) {
            err = simdutf::error_code::SURROGATE;
            out += 3; // U+FFFD
        } else {
            out += utf8_len_of_codepoint(cp);
        }
    }
    return { err, out };
}

size_t scalar_convert_valid_utf16le_to_utf8(const char16_t* input, size_t length, char* output) {
    char* out = output;
    for (size_t i = 0; i < length; i++) {
        uint32_t cp = static_cast<uint32_t>(input[i]);
        if (cp >= 0xD800 && cp <= 0xDBFF && i + 1 < length && input[i + 1] >= 0xDC00 && input[i + 1] <= 0xDFFF) {
            cp = 0x10000 + ((cp - 0xD800) << 10) + static_cast<uint32_t>(input[i + 1] - 0xDC00);
            i += 1;
        } else if (cp >= 0xD800 && cp <= 0xDFFF) {
            cp = 0xFFFD;
        }
        emit_utf8_codepoint(out, cp);
    }
    return static_cast<size_t>(out - output);
}

SIMDUTFResult scalar_convert_utf16le_to_utf8_with_errors(const char16_t* input, size_t length, char* output) {
    char* out = output;
    size_t consumed = 0;
    for (size_t i = 0; i < length;) {
        uint32_t cp = static_cast<uint32_t>(input[i]);
        bool high_pair = false;
        if (cp >= 0xD800 && cp <= 0xDBFF && i + 1 < length && input[i + 1] >= 0xDC00 && input[i + 1] <= 0xDFFF) {
            cp = 0x10000 + ((cp - 0xD800) << 10) + static_cast<uint32_t>(input[i + 1] - 0xDC00);
            high_pair = true;
            consumed = 2;
        } else {
            consumed = 1;
        }
        if (!high_pair && cp >= 0xD800 && cp <= 0xDFFF)
            return { simdutf::error_code::SURROGATE, i }; // westmere count = input units consumed
        emit_utf8_codepoint(out, cp);
        i += consumed;
    }
    return { simdutf::error_code::SUCCESS, static_cast<size_t>(out - output) };
}

SIMDUTFResult scalar_convert_utf8_to_utf16le_with_errors(const char* input, size_t length, char16_t* output) {
    size_t i = 0;
    size_t w = 0;
    while (i < length) {
        uint32_t cp;
        size_t seq_len;
        int e = decode_utf8_sequence(input, length, i, cp, seq_len);
        if (e != simdutf::error_code::SUCCESS)
            return { e, i };
        if (cp >= 0x10000) {
            cp -= 0x10000;
            output[w++] = static_cast<char16_t>(0xD800 + (cp >> 10));
            output[w++] = static_cast<char16_t>(0xDC00 + (cp & 0x3FF));
        } else {
            output[w++] = static_cast<char16_t>(cp);
        }
        i += seq_len;
    }
    return { simdutf::error_code::SUCCESS, w };
}

size_t scalar_utf16_length_from_utf8(const char* input, size_t length) {
    size_t n = 0;
    for (size_t i = 0; i < length;) {
        uint8_t b = static_cast<uint8_t>(input[i]);
        if (b < 0x80) {
            n += 1;
            i += 1;
        } else if ((b & 0xE0) == 0xC0) {
            n += 1;
            i += 2;
        } else if ((b & 0xF0) == 0xE0) {
            n += 1;
            i += 3;
        } else if ((b & 0xF8) == 0xF0) {
            n += 2;
            i += 4;
        } else {
            n += 1;
            i += 1;
        }
    }
    return n;
}

size_t scalar_utf8_length_from_latin1(const char* input, size_t length) {
    size_t out = length;
    for (size_t i = 0; i < length; i++)
        if (static_cast<uint8_t>(input[i]) >= 0x80)
            out += 1;
    return out;
}

// ── base64 ───────────────────────────────────────────────────────────────────

static const char B64_STD[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
static const char B64_URL[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";

// simdutf's URL-safe encoder emits no padding ('='); the standard encoder pads.
size_t scalar_base64_length_from_binary(size_t length, bool urlsafe) {
    size_t full = length / 3;
    size_t rem = length % 3;
    if (urlsafe)
        return full * 4 + (rem == 1 ? 2 : rem == 2 ? 3 : 0);
    return ((length + 2) / 3) * 4;
}

size_t scalar_binary_to_base64(const char* input, size_t length, char* output, bool urlsafe) {
    const char* table = urlsafe ? B64_URL : B64_STD;
    char* out = output;
    size_t i = 0;
    for (; i + 3 <= length; i += 3) {
        uint32_t v = (static_cast<uint8_t>(input[i]) << 16) | (static_cast<uint8_t>(input[i + 1]) << 8) | static_cast<uint8_t>(input[i + 2]);
        *out++ = table[(v >> 18) & 63];
        *out++ = table[(v >> 12) & 63];
        *out++ = table[(v >> 6) & 63];
        *out++ = table[v & 63];
    }
    size_t rem = length - i;
    if (rem == 1) {
        uint32_t v = static_cast<uint8_t>(input[i]) << 16;
        *out++ = table[(v >> 18) & 63];
        *out++ = table[(v >> 12) & 63];
        if (!urlsafe) {
            *out++ = '=';
            *out++ = '=';
        }
    } else if (rem == 2) {
        uint32_t v = (static_cast<uint8_t>(input[i]) << 16) | (static_cast<uint8_t>(input[i + 1]) << 8);
        *out++ = table[(v >> 18) & 63];
        *out++ = table[(v >> 12) & 63];
        *out++ = table[(v >> 6) & 63];
        if (!urlsafe)
            *out++ = '=';
    }
    return static_cast<size_t>(out - output);
}

size_t scalar_base64_length_from_binary_with_lines(size_t length, size_t line_length) {
    size_t base = scalar_base64_length_from_binary(length, /*urlsafe=*/false);
    if (base == 0)
        return 0;
    return base + (base - 1) / line_length;
}

size_t scalar_binary_to_base64_with_lines(const char* input, size_t length, char* output, size_t line_length, bool urlsafe) {
    const char* table = urlsafe ? B64_URL : B64_STD;
    char* out = output;
    size_t i = 0;
    size_t col = 0;
    for (; i + 3 <= length; i += 3) {
        if (col == line_length) {
            *out++ = '\n';
            col = 0;
        }
        uint32_t v = (static_cast<uint8_t>(input[i]) << 16) | (static_cast<uint8_t>(input[i + 1]) << 8) | static_cast<uint8_t>(input[i + 2]);
        *out++ = table[(v >> 18) & 63];
        *out++ = table[(v >> 12) & 63];
        *out++ = table[(v >> 6) & 63];
        *out++ = table[v & 63];
        col += 4;
    }
    size_t rem = length - i;
    if (rem > 0) {
        if (col == line_length) {
            *out++ = '\n';
            col = 0;
        }
        if (rem == 1) {
            uint32_t v = static_cast<uint8_t>(input[i]) << 16;
            *out++ = table[(v >> 18) & 63];
            *out++ = table[(v >> 12) & 63];
            *out++ = '=';
            *out++ = '=';
        } else {
            uint32_t v = (static_cast<uint8_t>(input[i]) << 16) | (static_cast<uint8_t>(input[i + 1]) << 8);
            *out++ = table[(v >> 18) & 63];
            *out++ = table[(v >> 12) & 63];
            *out++ = table[(v >> 6) & 63];
            *out++ = '=';
        }
    }
    return static_cast<size_t>(out - output);
}

// Decode. `accept_std`/`accept_url` pick the alphabets; `accept_garbage` skips
// any non-alphabet character (simdutf base64_default_or_url_accept_garbage).
//
// This replicates simdutf's scalar base64_to_binary_safe_impl exactly, with the
// runtime-dispatched fast path pinned to the scalar implementation. simdutf's
// SSE4.2 westmere implementation does not override the base64 decode methods —
// it inherits the generic implementation, whose fast path is itself
// scalar::base64::base64_to_binary_details_impl — so this produces the very
// same error codes, error positions, and written bytes as the real westmere
// decode for every input. All of the functions used here are pure C++
// table/arithmetic (no SIMD intrinsics).
SIMDUTFResult scalar_base64_to_binary_safe(const char* input, size_t length, char* output, size_t& outlen,
                                           bool accept_std, bool accept_url, bool accept_garbage, bool loose) {
    (void)loose;
    simdutf::base64_options options;
    if (accept_garbage) {
        options = simdutf::base64_default_or_url_accept_garbage;
    } else if (accept_std && accept_url) {
        options = simdutf::base64_default_or_url;
    } else if (accept_url) {
        options = simdutf::base64_url;
    } else {
        options = simdutf::base64_default;
    }
    // The 5-argument base64_to_binary_safe (used by the strict wrapper) defaults
    // to last_chunk_handling_options::loose; the lenient wrapper passes loose
    // explicitly. Both map here.
    auto last_chunk_options = simdutf::last_chunk_handling_options::loose;

    size_t remaining_input_length = length;
    size_t remaining_output_length = outlen;
    size_t input_position = 0;
    size_t output_position = 0;

    // First pass: decode as much as the output buffer can hold (in whole
    // 4-symbol groups) using the fast path.
    size_t safe_input = (std::min)(
        remaining_input_length,
        simdutf::base64_length_from_binary(remaining_output_length / 3 * 3, options));
    bool done_with_partial = (safe_input == remaining_input_length);
    simdutf::full_result r = simdutf::scalar::base64::base64_to_binary_details_impl(
        input, safe_input, output, options,
        done_with_partial ? last_chunk_options
                          : simdutf::last_chunk_handling_options::only_full_chunks);
    input_position += r.input_count;
    output_position += r.output_count;
    remaining_input_length -= r.input_count;
    remaining_output_length -= r.output_count;
    if (r.error != simdutf::error_code::SUCCESS) {
        outlen = output_position;
        return { r.error, input_position };
    }
    if (done_with_partial) {
        outlen = output_position;
        return { simdutf::error_code::SUCCESS, input_position };
    }

    // Decode the rest of the input with the safe (capacity-checked) path.
    r = simdutf::scalar::base64::base64_to_binary_details_safe_impl(
        input + input_position, remaining_input_length, output + output_position,
        remaining_output_length, options, last_chunk_options);
    input_position += r.input_count;
    output_position += r.output_count;
    remaining_input_length -= r.input_count;
    remaining_output_length -= r.output_count;
    if (r.error != simdutf::error_code::SUCCESS) {
        outlen = output_position;
        return { r.error, input_position };
    }
    if (input_position < length) {
        // Do not end on a trailing ignorable character (JavaScript Base64
        // semantics: consume no character after trailing whitespace).
        while (input_position > 0 &&
               simdutf::base64_ignorable(input[input_position - 1], options)) {
            input_position--;
        }
    }
    outlen = output_position;
    return { simdutf::error_code::SUCCESS, input_position };
}

} // namespace

extern "C" {

bool simdutf__validate_utf8(const char* buf, size_t len)
{
    if (simdutf_is_stub())
        return scalar_validate_utf8(buf, len);
    return simdutf::validate_utf8(buf, len);
}

SIMDUTFResult simdutf__validate_utf8_with_errors(const char* buf, size_t len)
{
    if (simdutf_is_stub()) {
        auto r = scalar_validate_utf8_with_errors(buf, len);
        return { r.error, r.count };
    }
    auto res = simdutf::validate_utf8_with_errors(buf, len);
    return { res.error, res.count };
}

bool simdutf__validate_ascii(const char* buf, size_t len)
{
    if (simdutf_is_stub())
        return scalar_validate_ascii(buf, len);
    return simdutf::validate_ascii(buf, len);
}

SIMDUTFResult simdutf__validate_ascii_with_errors(const char* buf, size_t len)
{
    if (simdutf_is_stub()) {
        auto r = scalar_validate_ascii_with_errors(buf, len);
        return { r.error, r.count };
    }
    auto res = simdutf::validate_ascii_with_errors(buf, len);
    return { res.error, res.count };
}

bool simdutf__validate_utf16le(const char16_t* buf, size_t len)
{
    if (simdutf_is_stub())
        return scalar_validate_utf16le(buf, len);
    return simdutf::validate_utf16le(buf, len);
}

SIMDUTFResult
simdutf__convert_utf8_to_utf16le_with_errors(const char* buf, size_t len,
    char16_t* utf16_output)
{
    if (simdutf_is_stub()) {
        auto r = scalar_convert_utf8_to_utf16le_with_errors(buf, len, utf16_output);
        return { r.error, r.count };
    }
    auto res = simdutf::convert_utf8_to_utf16le_with_errors(buf, len, utf16_output);
    return { res.error, res.count };
}

SIMDUTFResult simdutf__convert_utf16le_to_utf8_with_errors(const char16_t* buf,
    size_t len,
    char* utf8_buffer)
{
    if (simdutf_is_stub()) {
        auto r = scalar_convert_utf16le_to_utf8_with_errors(buf, len, utf8_buffer);
        return { r.error, r.count };
    }
    auto res = simdutf::convert_utf16le_to_utf8_with_errors(buf, len, utf8_buffer);
    return { res.error, res.count };
}

size_t simdutf__convert_valid_utf16le_to_utf8(const char16_t* buf, size_t len,
    char* utf8_buffer)
{
    if (simdutf_is_stub())
        return scalar_convert_valid_utf16le_to_utf8(buf, len, utf8_buffer);
    return simdutf::convert_valid_utf16le_to_utf8(buf, len, utf8_buffer);
}

size_t simdutf__utf8_length_from_utf16le(const char16_t* input, size_t length)
{
    if (simdutf_is_stub())
        return scalar_utf8_length_from_utf16le(input, length);
    return simdutf::utf8_length_from_utf16le(input, length);
}

// Unlike the non-validating variant above, this charges 3 bytes (U+FFFD) per
// unpaired surrogate, matching the replacement encoder's output. `.count` is
// documented to be correct even when `.error` is SURROGATE.
size_t simdutf__utf8_length_from_utf16le_with_replacement(const char16_t* input, size_t length)
{
    if (simdutf_is_stub()) {
        auto r = scalar_utf8_length_from_utf16le_with_replacement(input, length);
        return r.count;
    }
    return simdutf::utf8_length_from_utf16le_with_replacement(input, length).count;
}

size_t simdutf__utf16_length_from_utf8(const char* input, size_t length)
{
    if (simdutf_is_stub())
        return scalar_utf16_length_from_utf8(input, length);
    return simdutf::utf16_length_from_utf8(input, length);
}

size_t simdutf__utf8_length_from_latin1(const char* input, size_t length)
{
    if (simdutf_is_stub())
        return scalar_utf8_length_from_latin1(input, length);
    return simdutf::utf8_length_from_latin1(input, length);
}

size_t simdutf__base64_encode(const char* input, size_t length, char* output, int is_urlsafe)
{
    if (simdutf_is_stub())
        return scalar_binary_to_base64(input, length, output, is_urlsafe != 0);
    return simdutf::binary_to_base64(input, length, output, is_urlsafe ? simdutf::base64_url : simdutf::base64_default);
}

size_t simdutf__base64_length_from_binary(size_t length, int is_urlsafe)
{
    if (simdutf_is_stub())
        return scalar_base64_length_from_binary(length, is_urlsafe != 0);
    return simdutf::base64_length_from_binary(length, is_urlsafe ? simdutf::base64_url : simdutf::base64_default);
}

SIMDUTFResult simdutf__base64_decode_from_binary(const char* input, size_t length, char* output, size_t outlen_, int is_urlsafe)
{
    size_t outlen = outlen_;
    if (simdutf_is_stub()) {
        bool url = is_urlsafe != 0;
        auto r = scalar_base64_to_binary_safe(input, length, output, outlen,
            /*accept_std=*/!url, /*accept_url=*/url,
            /*accept_garbage=*/false, /*loose=*/false);
        if (r.error == simdutf::error_code::SUCCESS)
            return { .error = 0, .count = outlen };
        return { .error = r.error, .count = r.count };
    }
    auto res = simdutf::base64_to_binary_safe(input, length, output, outlen, is_urlsafe ? simdutf::base64_url : simdutf::base64_default);

    if (res.error == simdutf::error_code::SUCCESS) {
        return { .error = 0, .count = outlen };
    }

    return { .error = res.error, .count = res.count };
}

// Lenient base64 decoding for Node.js Buffer semantics ("base64" and
// "base64url"): both the standard and URL-safe alphabets are accepted,
// whitespace and any other non-alphabet characters are skipped, and decoding
// stops at the first '='. This is simdutf's base64_default_or_url_accept_garbage
// mode combined with loose handling of the final chunk.
SIMDUTFResult simdutf__base64_decode_from_binary_lenient(const char* input, size_t length, char* output, size_t outlen_)
{
    size_t outlen = outlen_;
    if (simdutf_is_stub()) {
        auto r = scalar_base64_to_binary_safe(input, length, output, outlen,
            /*accept_std=*/true, /*accept_url=*/true,
            /*accept_garbage=*/true, /*loose=*/true);
        if (r.error == simdutf::error_code::SUCCESS)
            return { .error = 0, .count = outlen };
        return { .error = r.error, .count = r.count };
    }
    auto res = simdutf::base64_to_binary_safe(input, length, output, outlen,
        simdutf::base64_default_or_url_accept_garbage,
        simdutf::last_chunk_handling_options::loose);

    if (res.error == simdutf::error_code::SUCCESS) {
        return { .error = 0, .count = outlen };
    }

    return { .error = res.error, .count = res.count };
}
}

// BoringSSL is built with BORINGSSL_PEM_FAST_PUBLIC_BASE64 (scripts/build/deps/boringssl.ts),
// which routes the base64 of PEM CERTIFICATE / CRL / PUBLIC KEY blocks here instead of through
// its constant-time codec. Private-key PEM never reaches these. Contract: <openssl/pem.h>.
extern "C" int OPENSSL_pem_public_base64_decode(uint8_t* out, size_t* out_len, size_t max_out, const uint8_t* in, size_t in_len)
{
    size_t written = max_out;
    if (simdutf_is_stub()) {
        auto r = scalar_base64_to_binary_safe(reinterpret_cast<const char*>(in), in_len,
            reinterpret_cast<char*>(out), written,
            /*accept_std=*/true, /*accept_url=*/false,
            /*accept_garbage=*/false, /*loose=*/false);
        if (r.error != simdutf::error_code::SUCCESS)
            return 0;
    } else {
        auto res = simdutf::base64_to_binary_safe(reinterpret_cast<const char*>(in), in_len, reinterpret_cast<char*>(out), written, simdutf::base64_default);
        if (res.error != simdutf::error_code::SUCCESS)
            return 0;
    }
    // simdutf tolerates missing '=' padding; PEM (like EVP_DecodeUpdate, OpenSSL and Go) does not.
    size_t padding = 0;
    for (size_t i = in_len; i > 0; i--) {
        uint8_t c = in[i - 1];
        if (c == '=')
            padding++;
        else if (c != '\n' && c != '\r' && c != ' ' && c != '\t' && c != '\f' && c != '\v')
            break;
    }
    if (padding != (3 - written % 3) % 3)
        return 0;
    *out_len = written;
    return 1;
}

extern "C" size_t OPENSSL_pem_public_base64_encode(char* out, size_t max_out, const uint8_t* in, size_t in_len)
{
    constexpr size_t lineLength = 64;
    size_t needed;
    size_t written;
    if (simdutf_is_stub()) {
        needed = scalar_base64_length_from_binary_with_lines(in_len, lineLength) + 1;
        if (in_len == 0 || needed > max_out)
            return 0;
        written = scalar_binary_to_base64_with_lines(reinterpret_cast<const char*>(in), in_len, out, lineLength, false);
    } else {
        needed = simdutf::base64_length_from_binary_with_lines(in_len, simdutf::base64_default, lineLength) + 1;
        if (in_len == 0 || needed > max_out)
            return 0;
        written = simdutf::binary_to_base64_with_lines(reinterpret_cast<const char*>(in), in_len, out, lineLength, simdutf::base64_default);
    }
    // EVP_EncodeFinal terminates the last line too.
    out[written++] = '\n';
    return written;
}'''

p = pathlib.Path(sys.argv[1])
src = p.read_text()

MARKER = "static bool simdutf_is_stub()"
if MARKER in src:
    sys.stdout.write("bun-simdutf.cpp: already patched -- OK\n")
    sys.exit(0)

if src != ORIGINAL:
    sys.stderr.write(
        "ERROR: bun-simdutf.cpp does not match the expected upstream content "
        "(patch 29 targets bun rev 26e7a4b3690dce60d4dcd7f47a12b531deb00837); "
        "refusing to patch\n"
    )
    sys.exit(1)

p.write_text(NEW)
sys.stdout.write("bun-simdutf.cpp: patched (scalar simdutf fallbacks for pre-SSE4.2 CPUs)\n")
sys.exit(0)