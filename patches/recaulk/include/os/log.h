/*
 * Copyright (c) 2025
 *
 * Permission to use, copy, modify, and distribute this software for any
 * purpose with or without fee is hereby granted, provided that the above
 * copyright notice and this permission notice appear in all copies.
 *
 * THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
 * WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
 * MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
 * ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
 * WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
 * ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
 * OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
 *
 * Adapted from Recaulk's src/include/os/log.h (MIT) for the in-tree 10.9
 * shim: the MacPorts support header is dropped and the entry points are
 * declared rather than inline so the vendored Recaulk C files supply them.
 * Recaulk deliberately disables logging, so this is a no-op compatibility
 * layer, not a replacement logging system.
 */
#ifndef RECAULK_OS_LOG_H
#define RECAULK_OS_LOG_H

#include <sys/cdefs.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct os_log_s *os_log_t;
typedef unsigned char os_log_type_t;

#define OS_LOG_TYPE_DEFAULT ((os_log_type_t)0x00)
#define OS_LOG_TYPE_INFO ((os_log_type_t)0x01)
#define OS_LOG_TYPE_DEBUG ((os_log_type_t)0x02)
#define OS_LOG_TYPE_ERROR ((os_log_type_t)0x10)
#define OS_LOG_TYPE_FAULT ((os_log_type_t)0x11)

#define OS_LOG_DEFAULT ((os_log_t)0)
#define OS_LOG_DISABLED ((os_log_t)0)

os_log_t os_log_create(const char *subsystem, const char *category);
int os_log_type_enabled(os_log_t oslog, os_log_type_t type);

/* Recaulk's logging is disabled; keep the variadic entry points no-ops. */
#define os_log_with_type(log, type, ...) \
    do { (void)(log); (void)(type); } while (0)
#define os_log(log, ...) do { (void)(log); } while (0)
#define os_log_info(log, ...) do { (void)(log); } while (0)
#define os_log_debug(log, ...) do { (void)(log); } while (0)
#define os_log_error(log, ...) do { (void)(log); } while (0)
#define os_log_fault(log, ...) do { (void)(log); } while (0)

#ifdef __cplusplus
}
#endif

#endif /* RECAULK_OS_LOG_H */
