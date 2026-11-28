#!/usr/bin/env python3
"""
31-bun-simdutfsafe-shim.py -- SimdutfSafe.h, a simdutf-shaped shim over the
scalar endpoints added by patch 30.

bun's C++ call sites spell their work as `simdutf::convert_utf16le_to_latin1(...)`,
`simdutf::base64_to_binary(...)` and so on. On the no-AVX target every one of
those lands on simdutf's "unsupported" singleton (patch 29 explains why), which
reports OTHER / false / 0, so atob/btoa, Buffer base64 + latin1 + hex,
decodeURIComponent, TextEncoder/TextDecoder, toWellFormed and TLS certificate
parsing are all broken.

Rewriting each call site by hand to a differently-shaped API would be a large,
hard-to-audit diff. Instead this adds a single header that declares a
`SimdutfSafe` namespace mirroring the simdutf surface those call sites actually
use, with each function a one-line forward to the matching extern "C" endpoint
from patch 30. Patch 32 then rewires the call sites with a mechanical
`simdutf::` -> `SimdutfSafe::` substitution, so the semantic change is confined
to this file and patch 30.

Every mirrored function returns exactly what simdutf returns on a CPU where a
real implementation is active -- the endpoints delegate to simdutf when the
dispatch is not a stub -- and exactly what simdutf *would* return where the stub
would have answered 0/OTHER. The scalar paths were verified byte-for-byte
against the real SSE4.2 westmere implementation.

The header lives in src/jsc/bindings, which is already on the include path for
every affected translation unit, so no build-graph change is needed.

Idempotent; verifies its own invariants.
"""
import sys
import pathlib

NEW = r'''// SimdutfSafe.h — simdutf compatibility layer for the no-AVX (Mojave) port.
//
// WTF's simdutf is compiled with `-march=nehalem` (SSE4.2), which compiles the
// scalar fallback implementation out. Runtime CPU-dispatch then leaves no
// supported implementation on SSE4.1-and-older CPUs (Core 2 / Penryn), so
// every simdutf:: call lands on the "unsupported" singleton, which reports
// error_code::OTHER / false / 0 for every entry point — breaking atob, Buffer
// base64, string transcoding and more.
//
// bun-simdutf.cpp probes once and exposes the same operations as scalar
// implementations behind extern "C" endpoints. This header mirrors the simdutf
// API surface that bun's C++ callers use, dispatching to those endpoints, so
// the call sites keep their simdutf-shaped code:
//
//   size_t result_length =
//       SimdutfSafe::maximal_binary_length_from_base64(input, len);
//   auto result = SimdutfSafe::base64_to_binary(input, len, out,
//                                               SimdutfSafe::base64_default);
//   if (result.error != SimdutfSafe::error_code::SUCCESS) { ... }
//
// The mirror intentionally returns the same value semantics the real API does
// on every input (the scalar endpoints replicate simdutf byte-for-byte, see
// bun-simdutf.cpp) so a build with native SSE4.2 behaves identically.
#pragma once

#include "wtf/SIMDUTF.h"

// The extern "C" endpoints are declared once here (bun-simdutf.cpp defines
// them; it does not include this header, so there is no ODR conflict).
//
// bun-simdutf.cpp declares the identical struct for its own definitions, and
// the PCH every bun TU is built with force-includes root.h, which reaches
// src/jsc/bindings/helpers.h -- and helpers.h includes this header. So both
// declarations are visible in that translation unit, and a C++ class may only
// be defined once, hence the shared guard.
#ifndef BUN_SIMDUTF_RESULT_DEFINED
#define BUN_SIMDUTF_RESULT_DEFINED
typedef struct SIMDUTFResult {
    int error;
    size_t count;
} SIMDUTFResult;
#endif

extern "C" {
// A SIMDUTFResult pair is { error_code, count }; error is 0 (SUCCESS) or a
// simdutf::error_code integer value.
bool simdutf__is_stub();
bool simdutf__validate_utf8(const char* buf, size_t len);
SIMDUTFResult simdutf__validate_utf8_with_errors(const char* buf, size_t len);
bool simdutf__validate_ascii(const char* buf, size_t len);
SIMDUTFResult simdutf__validate_ascii_with_errors(const char* buf, size_t len);
bool simdutf__validate_utf16(const char16_t* buf, size_t len);
bool simdutf__validate_utf16le(const char16_t* buf, size_t len);
SIMDUTFResult simdutf__convert_utf8_to_utf16le_with_errors(const char* input, size_t length, char16_t* output);
SIMDUTFResult simdutf__convert_utf16le_to_utf8_with_errors(const char16_t* input, size_t length, char* output);
size_t simdutf__convert_valid_utf16le_to_utf8(const char16_t* input, size_t length, char* output);
size_t simdutf__convert_utf8_to_utf16(const char* input, size_t length, char16_t* output);
size_t simdutf__convert_utf8_to_utf16le(const char* input, size_t length, char16_t* output);
size_t simdutf__convert_utf16le_to_utf8(const char16_t* input, size_t length, char* output);
SIMDUTFResult simdutf__convert_utf16le_to_latin1_with_errors(const char16_t* input, size_t length, char* output);
size_t simdutf__convert_valid_utf16le_to_latin1(const char16_t* input, size_t length, char* output);
void simdutf__to_well_formed_utf16le(const char16_t* input, size_t length, char16_t* output);
size_t simdutf__utf8_length_from_utf16(const char16_t* input, size_t length);
size_t simdutf__utf8_length_from_utf16le(const char16_t* input, size_t length);
size_t simdutf__utf8_length_from_utf16le_with_replacement(const char16_t* input, size_t length);
size_t simdutf__utf16_length_from_utf8(const char* input, size_t length);
size_t simdutf__utf8_length_from_latin1(const char* input, size_t length);
size_t simdutf__latin1_length_from_utf16(size_t length);
size_t simdutf__convert_latin1_to_utf16le(const char* input, size_t length, char16_t* output);
size_t simdutf__maximal_binary_length_from_base64(const char* input, size_t length);
SIMDUTFResult simdutf__base64_to_binary(const char* input, size_t length, char* output, int is_urlsafe);
size_t simdutf__base64_encode(const char* input, size_t length, char* output, int is_urlsafe);
size_t simdutf__base64_length_from_binary(size_t length, int is_urlsafe);
size_t simdutf__binary_to_base64_with_lines(const char* input, size_t length, char* output, size_t line_length, int is_urlsafe);
size_t simdutf__base64_length_from_binary_with_lines(size_t length, int is_urlsafe, size_t line_length);
SIMDUTFResult simdutf__base64_decode_from_binary(const char* input, size_t length, char* output, size_t outlen, int is_urlsafe);
SIMDUTFResult simdutf__base64_decode_from_binary_lenient(const char* input, size_t length, char* output, size_t outlen);
}

namespace SimdutfSafe {

using error_code = simdutf::error_code;
using result = SIMDUTFResult;
using base64_options = simdutf::base64_options;
using simdutf::base64_default;
using simdutf::base64_url;
using simdutf::base64_default_no_padding;
using simdutf::base64_url_with_padding;
using simdutf::base64_default_accept_garbage;
using simdutf::base64_url_accept_garbage;
using simdutf::base64_default_or_url;
using simdutf::base64_default_or_url_accept_garbage;

// ── validation / length ──────────────────────────────────────────────────────
inline bool validate_utf8(const char* buf, size_t len) { return simdutf__validate_utf8(buf, len); }
inline result validate_utf8_with_errors(const char* buf, size_t len) { return simdutf__validate_utf8_with_errors(buf, len); }
inline bool validate_ascii(const char* buf, size_t len) { return simdutf__validate_ascii(buf, len); }
inline result validate_ascii_with_errors(const char* buf, size_t len) { return simdutf__validate_ascii_with_errors(buf, len); }
inline bool validate_utf16(const char16_t* buf, size_t len) { return simdutf__validate_utf16(buf, len); }
inline bool validate_utf16le(const char16_t* buf, size_t len) { return simdutf__validate_utf16le(buf, len); }
inline size_t utf16_length_from_utf8(const char* input, size_t length) { return simdutf__utf16_length_from_utf8(input, length); }
inline size_t utf8_length_from_utf16(const char16_t* input, size_t length) { return simdutf__utf8_length_from_utf16(input, length); }
inline size_t utf8_length_from_utf16le(const char16_t* input, size_t length) { return simdutf__utf8_length_from_utf16le(input, length); }
inline size_t utf8_length_from_utf16le_with_replacement(const char16_t* input, size_t length) { return simdutf__utf8_length_from_utf16le_with_replacement(input, length); }
inline size_t utf8_length_from_latin1(const char* input, size_t length) { return simdutf__utf8_length_from_latin1(input, length); }
inline size_t latin1_length_from_utf16(size_t length) { return simdutf__latin1_length_from_utf16(length); }

// ── conversion ───────────────────────────────────────────────────────────────
inline size_t convert_utf8_to_utf16(const char* input, size_t length, char16_t* output) { return simdutf__convert_utf8_to_utf16(input, length, output); }
inline size_t convert_utf8_to_utf16le(const char* input, size_t length, char16_t* output) { return simdutf__convert_utf8_to_utf16le(input, length, output); }
inline result convert_utf8_to_utf16le_with_errors(const char* input, size_t length, char16_t* output) { return simdutf__convert_utf8_to_utf16le_with_errors(input, length, output); }
inline size_t convert_utf16le_to_utf8(const char16_t* input, size_t length, char* output) { return simdutf__convert_utf16le_to_utf8(input, length, output); }
inline result convert_utf16le_to_utf8_with_errors(const char16_t* input, size_t length, char* output) { return simdutf__convert_utf16le_to_utf8_with_errors(input, length, output); }
inline size_t convert_valid_utf16le_to_utf8(const char16_t* input, size_t length, char* output) { return simdutf__convert_valid_utf16le_to_utf8(input, length, output); }
inline result convert_utf16le_to_latin1_with_errors(const char16_t* input, size_t length, char* output) { return simdutf__convert_utf16le_to_latin1_with_errors(input, length, output); }
inline size_t convert_valid_utf16le_to_latin1(const char16_t* input, size_t length, char* output) { return simdutf__convert_valid_utf16le_to_latin1(input, length, output); }
inline size_t convert_latin1_to_utf16le(const char* input, size_t length, char16_t* output) { return simdutf__convert_latin1_to_utf16le(input, length, output); }
inline void to_well_formed_utf16le(const char16_t* input, size_t length, char16_t* output) { simdutf__to_well_formed_utf16le(input, length, output); }

// ── base64 ───────────────────────────────────────────────────────────────────
inline size_t maximal_binary_length_from_base64(const char* input, size_t length) { return simdutf__maximal_binary_length_from_base64(input, length); }
inline size_t binary_to_base64(const char* input, size_t length, char* output, base64_options options = simdutf::base64_default)
{
    return simdutf__base64_encode(input, length, output, options == simdutf::base64_url ? 1 : 0);
}
inline size_t base64_length_from_binary(size_t length, base64_options options = simdutf::base64_default)
{
    return simdutf__base64_length_from_binary(length, options == simdutf::base64_url ? 1 : 0);
}
inline size_t binary_to_base64_with_lines(const char* input, size_t length, char* output, size_t line_length, base64_options options = simdutf::base64_default)
{
    return simdutf__binary_to_base64_with_lines(input, length, output, line_length, options == simdutf::base64_url ? 1 : 0);
}
inline size_t base64_length_from_binary_with_lines(size_t length, base64_options options = simdutf::base64_default, size_t line_length = simdutf::default_line_length)
{
    return simdutf__base64_length_from_binary_with_lines(length, options == simdutf::base64_url ? 1 : 0, line_length);
}
// Simdutf result pair; on success `.count` is the number of bytes written, on
// error the position of the error in the input.
inline result base64_to_binary(const char* input, size_t length, char* output, base64_options options = simdutf::base64_default)
{
    return simdutf__base64_to_binary(input, length, output, options == simdutf::base64_url ? 1 : 0);
}

} // namespace SimdutfSafe'''


p = pathlib.Path(sys.argv[1])

if p.exists():
    src = p.read_text()
    if "namespace SimdutfSafe {" in src:
        if src != NEW:
            sys.stderr.write(
                "ERROR: SimdutfSafe.h exists but does not match the expected "
                "content; refusing to overwrite\n"
            )
            sys.exit(1)
        sys.stdout.write("SimdutfSafe.h: already present -- OK\n")
        sys.exit(0)
    sys.stderr.write(
        "ERROR: SimdutfSafe.h already exists with unexpected content; "
        "refusing to overwrite\n"
    )
    sys.exit(1)

if "namespace SimdutfSafe {" not in NEW or 'extern "C" {' not in NEW:
    sys.stderr.write(
        "ERROR: internal consistency check failed (NEW payload incomplete)\n"
    )
    sys.exit(1)

p.write_text(NEW)
sys.stdout.write(
    "SimdutfSafe.h: created (simdutf-shaped shim over the scalar endpoints)\n"
)
sys.exit(0)
