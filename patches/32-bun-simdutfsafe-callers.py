#!/usr/bin/env python3
"""
32-bun-simdutfsafe-callers.py -- route bun's direct simdutf:: call sites through
the SimdutfSafe shim.

Patch 29 fixed the simdutf calls that go through bun-simdutf.cpp. The remaining
call sites invoke simdutf:: directly from C++ and are equally broken on the
no-AVX target: simdutf's runtime dispatch finds no implementation on
SSE4.1-and-older CPUs, so every one of them gets error_code::OTHER, false or 0
back. In practice that means atob()/btoa(), Buffer.from(x, "base64" / "base64url"
/ "latin1" / "hex") and buffer.transcode, decodeURIComponent, TextEncoder /
TextDecoder, String.prototype.toWellFormed, and X.509 certificate parsing all
return empty strings, throw, or silently produce U+FFFD runs.

This patch makes the smallest possible change at the call sites: swap
`#include "wtf/SIMDUTF.h"` for the shim added by patch 31 (which includes it in
turn) and substitute `simdutf::` with `SimdutfSafe::`. The shim forwards to the
endpoints from patch 30, which run the scalar implementations when the dispatch
is a stub and call simdutf unchanged when it is not -- so a build on an SSE4.2
CPU behaves exactly as before, byte for byte.

The exact call sites are pinned below. If a file's simdutf-using lines do not
match the recorded set, the file has been edited since this patch was written
and the patch refuses to touch it rather than silently rewiring a call site
whose semantics it has not verified.

Idempotent; verifies its own invariants.
"""
import collections
import sys
import pathlib

# relpath -> the one include line it carries today, the exact set of lines that
# mention simdutf::, and how many simdutf:: occurrences that set holds.
SITES = {'src/jsc/bindings/Base64Helpers.cpp': {'include': '#include "wtf/SIMDUTF.h"',
                                        'lines': ['        size_t expected_length = '
                                                  'simdutf::latin1_length_from_utf16(span.size());',
                                                  '        auto result = '
                                                  'simdutf::convert_utf16le_to_latin1_with_errors(span.data(), '
                                                  'span.size(), '
                                                  'reinterpret_cast<char*>(ptr.data()));',
                                                  '    size_t result_length = '
                                                  'simdutf::maximal_binary_length_from_base64(reinterpret_cast<const '
                                                  'char*>(span.data()), '
                                                  'encodedString.length());',
                                                  '    auto result = '
                                                  'simdutf::base64_to_binary(reinterpret_cast<const '
                                                  'char*>(span.data()), span.size(), '
                                                  'reinterpret_cast<char*>(ptr.data()), '
                                                  'simdutf::base64_default);',
                                                  '    if (result.error != '
                                                  'simdutf::error_code::SUCCESS) {'],
                                        'n': 6},
 'src/jsc/bindings/BunObject.cpp': {'include': '#include "wtf/SIMDUTF.h"',
                                    'lines': ['        if (length <= String::MaxLength && '
                                              'simdutf::validate_ascii(reinterpret_cast<const '
                                              'char*>(data), length)) {',
                                              '            size_t u16Length = '
                                              'simdutf::utf16_length_from_utf8(reinterpret_cast<const '
                                              'char*>(data), length);',
                                              '        if (sliceLen <= String::MaxLength && '
                                              'simdutf::validate_ascii(reinterpret_cast<const '
                                              'char*>(sliceData), sliceLen)) {',
                                              '            size_t u16Length = '
                                              'simdutf::utf16_length_from_utf8(reinterpret_cast<const '
                                              'char*>(sliceData), sliceLen);',
                                              '                readBytes = start + bomOffset + '
                                              'simdutf::utf8_length_from_latin1(reinterpret_cast<const '
                                              'char*>(str.span8().data()), '
                                              'result.charactersConsumed);',
                                              '                readBytes = start + bomOffset + '
                                              'simdutf::utf8_length_from_utf16le(reinterpret_cast<const '
                                              'char16_t*>(str.span16().data()), '
                                              'result.charactersConsumed);'],
                                    'n': 6},
 'src/jsc/bindings/BunString.cpp': {'include': '#include "wtf/SIMDUTF.h"',
                                    'lines': ['    ASSERT(simdutf::validate_ascii(bytes, '
                                              'length));',
                                              '    if (simdutf::validate_ascii(bytes, length)) '
                                              '{',
                                              '    if (simdutf::validate_ascii(ptr, length)) {',
                                              '    if (simdutf::validate_utf8(bytes, length)) '
                                              '{',
                                              '        size_t u16Length = '
                                              'simdutf::utf16_length_from_utf8(bytes, length);',
                                              '        '
                                              'RELEASE_ASSERT(simdutf::convert_utf8_to_utf16(bytes, '
                                              'length, ptr.data()) == u16Length);',
                                              '    '
                                              'ASSERT_WITH_MESSAGE(simdutf::validate_utf16le(bytes, '
                                              'length), "This function only accepts ascii '
                                              'UTF16 strings");',
                                              '    size_t outLength = '
                                              'simdutf::latin1_length_from_utf16(length);',
                                              '    size_t latin1_length = '
                                              'simdutf::convert_valid_utf16le_to_latin1(bytes, '
                                              'length, reinterpret_cast<char*>(ptr.data()));',
                                              '    if (simdutf::validate_ascii(bytes, length)) '
                                              '{'],
                                    'n': 10},
 'src/jsc/bindings/JSX509Certificate.cpp': {'include': '#include <wtf/SIMDUTF.h>',
                                            'lines': ['    if '
                                                      '(simdutf::validate_ascii(span.data(), '
                                                      'span.size())) {'],
                                            'n': 1},
 'src/jsc/bindings/NodeTLS.cpp': {'include': '#include "wtf/SIMDUTF.h"',
                                  'lines': ['    size_t bodyLength = '
                                            'simdutf::base64_length_from_binary_with_lines(der.size(), '
                                            'simdutf::base64_default, lineLength);',
                                            '    offset += '
                                            'simdutf::binary_to_base64_with_lines(reinterpret_cast<const '
                                            'char*>(der.data()), der.size(), '
                                            'reinterpret_cast<char*>(buffer.data() + offset), '
                                            'lineLength, simdutf::base64_default);'],
                                  'n': 4},
 'src/jsc/bindings/decodeURIComponentSIMD.cpp': {'include': '#include <wtf/SIMDUTF.h>',
                                                 'lines': ['    const bool inputIsASCII = '
                                                           'simdutf::validate_ascii(reinterpret_cast<const '
                                                           'char*>(input.data()), '
                                                           'input.size());'],
                                                 'n': 1},
 'src/jsc/bindings/helpers.h': {'include': '#include "wtf/SIMDUTF.h"',
                                'lines': ['    if (!simdutf::validate_utf8(data, '
                                          'bytes.size())) [[unlikely]]',
                                          '    size_t utf16Length = '
                                          'simdutf::utf16_length_from_utf8(data, '
                                          'bytes.size());',
                                          '    '
                                          'RELEASE_ASSERT(simdutf::convert_utf8_to_utf16(data, '
                                          'bytes.size(), out.data()) == utf16Length);',
                                          '            size_t utf16Length = '
                                          'simdutf::utf16_length_from_utf8(reinterpret_cast<const '
                                          'char*>(untag(str.ptr)), str.len);',
                                          '            size_t utf16Length = '
                                          'simdutf::utf16_length_from_utf8(reinterpret_cast<const '
                                          'char*>(&untag(str.ptr)[ptr.off]), ptr.len);',
                                          '            size_t utf16Length = '
                                          'simdutf::utf16_length_from_utf8(reinterpret_cast<const '
                                          'char*>(untag(str.ptr)), str.len);',
                                          '            size_t utf16Length = '
                                          'simdutf::utf16_length_from_utf8(reinterpret_cast<const '
                                          'char*>(untag(str.ptr)), str.len);'],
                                'n': 7},
 'src/jsc/bindings/v8/V8String.cpp': {'include': '#include "wtf/SIMDUTF.h"',
                                      'lines': ['        return '
                                                'simdutf::utf8_length_from_latin1(reinterpret_cast<const '
                                                'char*>(span.data()), span.size());',
                                                '    if (simdutf::validate_utf16(span.data(), '
                                                'span.size())) {',
                                                '        return '
                                                'simdutf::utf8_length_from_utf16(span.data(), '
                                                'span.size());'],
                                      'n': 3},
 'src/jsc/bindings/wtf-bindings.cpp': {'include': '#include "wtf/SIMDUTF.h"',
                                       'lines': ['    return '
                                                 'simdutf::binary_to_base64(inputDataBuffer, '
                                                 'inputDataBufferSize, destinationDataBuffer, '
                                                 'simdutf::base64_url);'],
                                       'n': 2},
 'src/jsc/modules/NodeBufferModule.cpp': {'include': '#include "wtf/SIMDUTF.h"',
                                          'lines': ['        '
                                                    '(void)simdutf::convert_latin1_to_utf16le(data, '
                                                    'input.size(), units.begin());',
                                                    '        '
                                                    '(void)simdutf::convert_latin1_to_utf16le(data, '
                                                    'input.size(), units.begin());',
                                                    '        if '
                                                    '(!simdutf::validate_ascii(data, '
                                                    'input.size())) {',
                                                    '            '
                                                    '(void)simdutf::convert_latin1_to_utf16le(reinterpret_cast<const '
                                                    'char*>(decoded.span8().data()), '
                                                    'decoded.length(), units.begin());',
                                                    '        '
                                                    'simdutf::to_well_formed_utf16le(units.begin(), '
                                                    'lengthInChars, units.begin());',
                                                    '        auto result = '
                                                    'simdutf::convert_utf16le_to_latin1_with_errors(units.begin(), '
                                                    'units.size(), '
                                                    'reinterpret_cast<char*>(out.begin()));',
                                                    '        if (result.error == '
                                                    'simdutf::error_code::SUCCESS)',
                                                    '        '
                                                    '(void)simdutf::convert_latin1_to_utf16le(data, '
                                                    'length, '
                                                    'reinterpret_cast<char16_t*>(result.begin()));',
                                                    '        const size_t expected = '
                                                    'simdutf::utf16_length_from_utf8(data, '
                                                    'length);',
                                                    '        const size_t actual = '
                                                    'simdutf::convert_utf8_to_utf16le(data, '
                                                    'length, '
                                                    'reinterpret_cast<char16_t*>(result.begin()));',
                                                    '        const size_t expected = '
                                                    'simdutf::utf8_length_from_utf16le(sourceBuffer.begin(), '
                                                    'lengthInChars);',
                                                    '        const size_t actual = '
                                                    'simdutf::convert_utf16le_to_utf8(sourceBuffer.begin(), '
                                                    'lengthInChars, '
                                                    'reinterpret_cast<char*>(result.begin()));',
                                                    '            const size_t expected = '
                                                    'simdutf::utf8_length_from_utf16le(units.begin(), '
                                                    'units.size());',
                                                    '            const size_t actual = '
                                                    'simdutf::convert_utf16le_to_utf8(units.begin(), '
                                                    'units.size(), '
                                                    'reinterpret_cast<char*>(result.begin()));'],
                                          'n': 14},
 'src/jsc/modules/NodeBufferModule.h': {'include': '#include "wtf/SIMDUTF.h"',
                                        'lines': ['    RELEASE_AND_RETURN(throwScope, '
                                                  'JSValue::encode(jsBoolean(simdutf::validate_utf8(ptr, '
                                                  'byteLength))));',
                                                  '        '
                                                  'JSValue::encode(jsBoolean(simdutf::validate_ascii(ptr, '
                                                  'byteLength))));'],
                                        'n': 2}}


ROOT = pathlib.Path(sys.argv[1])

INCLUDE_NEW = '#include "SimdutfSafe.h"'

failures = []
patched = 0
already = 0

for rel in sorted(SITES):
    spec = SITES[rel]
    p = ROOT / rel
    if not p.exists():
        failures.append(f"{rel}: file not found")
        continue
    src = p.read_text()

    if INCLUDE_NEW in src:
        # Already rewired; confirm the substitution actually completed.
        if "simdutf::" in src:
            failures.append(f"{rel}: includes SimdutfSafe.h but simdutf:: still present")
        else:
            already += 1
        continue

    if src.count(spec["include"]) != 1:
        failures.append(f"{rel}: expected exactly one `{spec['include']}` line")
        continue

    got = collections.Counter(
        l.rstrip() for l in src.split("\n") if "simdutf::" in l
    )
    want = collections.Counter(spec["lines"])
    if got != want:
        failures.append(
            f"{rel}: simdutf:: call sites do not match the pinned set "
            f"(+{sum((want - got).values())} missing, "
            f"+{sum((got - want).values())} unexpected); refusing to patch"
        )
        continue
    if sum(l.count("simdutf::") for l in got.elements()) != spec["n"]:
        failures.append(f"{rel}: expected {spec['n']} simdutf:: occurrences, found {sum(got.values())}")
        continue

    out = src.replace(spec["include"], INCLUDE_NEW, 1)
    out = out.replace("simdutf::", "SimdutfSafe::")
    if "simdutf::" in out:
        failures.append(f"{rel}: substitution incomplete")
        continue
    if out.count(INCLUDE_NEW) != 1:
        failures.append(f"{rel}: shim include count is {out.count(INCLUDE_NEW)}, expected 1")
        continue

    p.write_text(out)
    patched += 1
    sys.stdout.write(f"{rel}: rewired {spec['n']} simdutf:: call site(s)\n")

if failures:
    for f in failures:
        sys.stderr.write(f"ERROR: {f}\n")
    sys.exit(1)

sys.stdout.write(
    f"call sites: {patched} file(s) patched, {already} already current, "
    f"{len(SITES)} total\n"
)
sys.exit(0)
