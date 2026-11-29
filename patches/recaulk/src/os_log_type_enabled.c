/*
 * os_log stubs (added macOS 10.12) -- Recaulk's custom polyfill, vendored
 * from https://github.com/Mavergreen/recaulk (MIT; see RECAULK).
 *
 * Logging is disabled; the entry points exist only so modern binaries link
 * and run.
 */

int os_log_type_enabled(void *log, int type) {
	(void)log; (void)type;
	return 0; /* logging disabled */
}
