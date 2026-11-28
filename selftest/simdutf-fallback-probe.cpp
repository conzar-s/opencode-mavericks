// simdutf-fallback-probe.cpp — is simdutf's scalar fallback kernel present,
// reachable, and equivalent to westmere?
//
// This is the whole patch-33 bug in miniature. Vendored, simdutf compiles with
// -march=nehalem, which is SSE4.2, so it sets SIMDUTF_CAN_ALWAYS_RUN_WESTMERE
// and compiles the scalar kernel OUT. Asking for the implementation that is not
// there -- SIMDUTF_FORCE_IMPLEMENTATION=fallback, simdutf's own dispatch hook --
// therefore lands on unsupported_implementation, and every result below turns
// into a zero or a silently-untouched buffer. That is exactly what the Core 2
// Duo (T9300, SSE4.1) does at runtime, with no env var at all.
//
// Build it twice against two copies of WebKit's amalgamated header:
//
//   clang++ -std=c++20 -march=nehalem -O1 -I <hdr-dir> -o probe probe.cpp
//   ./probe                                   # what this CPU dispatches to
//   SIMDUTF_FORCE_IMPLEMENTATION=fallback ./probe   # what the T9300 dispatches to
//   SIMDUTF_FORCE_IMPLEMENTATION=westmere ./probe   # the reference
//
// "vendored" and "patched" are compared by verify-simdutf-patches.py: with the
// vendored header the forced fallback must come back as the unsupported stub
// with the 0xab poison still in the buffer, and with the patched header it must
// come back as a real kernel whose results match westmere exactly.
#include <cstdio>
#include <cstring>
#include <string>

#define SIMDUTF_CPLUSPLUS20 1
#define SIMDUTF_CPLUSPLUS23 0
#include "simdutf_impl.h"
#include "simdutf_impl.cpp.h"

// 0xab fills the output buffer, so "the implementation wrote nothing" is
// visible in the output rather than looking like a plausible result.
static const unsigned char POISON = 0xab;

static void show16(const char* label, const char16_t* s, size_t units)
{
    printf("%-22s ", label);
    for (size_t i = 0; i < units; i++)
        printf("%04x ", (unsigned)(unsigned short)s[i]);
    printf("\n");
}

static void show8(const char* label, const char* s, size_t bytes)
{
    printf("%-22s ", label);
    for (size_t i = 0; i < bytes; i++)
        printf("%02x", (unsigned char)s[i]);
    printf("\n");
}

int main()
{
    printf("active            : %s\n", simdutf::get_active_implementation()->name().data());
    printf("available         :");
    for (const auto* impl : simdutf::get_available_implementations())
        printf(" %s", impl->name().data());
    printf("\n");

    // to_well_formed_utf16: the call that made String.prototype.toWellFormed
    // return uninitialized memory on the T9300. A lone high surrogate at index
    // 1, a valid pair at 3-4, plain 'a'/'b'/'c' elsewhere.
    {
        char16_t in[] = { 0x61, 0xd800, 0x62, 0xd83d, 0xde00, 0x63 };
        char16_t out[6];
        memset(out, POISON, sizeof(out));
        simdutf::to_well_formed_utf16(in, 6, out);
        show16("wellformed", out, 6);
        printf("validate_utf16    : %d\n", (int)simdutf::validate_utf16(in, 6));
    }

    // utf8_length_from_utf16le: returned 0 from the stub, under-allocating
    // every UTF-8 buffer downstream and shortening the corpus by 44340 bytes.
    {
        char16_t in[] = { 0x68, 0xe9, 0x6c, 0x6c, 0x6f }; // "héllo"
        printf("utf8_len_from_u16 : %zu\n", simdutf::utf8_length_from_utf16le(in, 5));
        char out[16] = { 0 };
        auto r = simdutf::convert_utf16le_to_utf8_with_errors(in, 5, out);
        printf("u16->u8_with_err  : %d %zu\n", (int)r.error, r.count);
        show8("u16->u8", out, 6);
    }

    // What patch 29's simdutf_is_stub() probe looks at. OTHER is 11.
    printf("validate_ascii    : %d\n", (int)simdutf::validate_ascii("ascii", 5));
    printf("ascii_with_errors : %d\n", (int)simdutf::validate_ascii_with_errors("ascii", 5).error);

    // base64 decode, the other surface patches 30-32 rewire.
    {
        const char* in = "aGVsbG8gd29ybGQ=";
        char out[32] = { 0 };
        auto r = simdutf::base64_to_binary(in, 16, out, simdutf::base64_default);
        printf("b64 decode        : %d %zu ", (int)r.error, r.count);
        for (size_t i = 0; i < r.count; i++)
            printf("%02x", (unsigned char)out[i]);
        printf("\n");
    }
    return 0;
}
