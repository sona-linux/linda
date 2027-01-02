#ifndef LINDA_WINE_SYS_H
#define LINDA_WINE_SYS_H

#include <windows.h>
#include <stdbool.h>
#include <string.h>
#include <tlhelp32.h>
#include <wchar.h>

/* Wine-specific PROCESSINFOCLASS (Wine include/winternl.h) that marks the given process
 * as a system process so it does not keep wineserver alive once all non-system Windows
 * processes exit, and returns a waitable event signaled on prefix shutdown.
 * On real Windows NtSetInformationProcess returns STATUS_INVALID_INFO_CLASS and we return NULL.
 *
 * Call this at process startup before creating windows or binding a thread desktop, because
 * wineserver's make_process_system handler releases existing thread desktop references. */
#define LINDA_WINE_MAKE_PROCESS_SYSTEM 1000u

typedef LONG(WINAPI *linda_nt_set_info_proc_fn)(
	HANDLE process_handle,
	ULONG info_class,
	PVOID info,
	ULONG info_len
);

static inline HANDLE linda_wine_mark_process_system(HANDLE process) {
	HMODULE ntdll = GetModuleHandleW(L"ntdll.dll");
	if (!ntdll) {
		return NULL;
	}
	FARPROC p = GetProcAddress(ntdll, "NtSetInformationProcess");
	if (!p) {
		return NULL;
	}
	linda_nt_set_info_proc_fn fn = NULL;
	memcpy(&fn, &p, sizeof(fn));
	HANDLE shutdown_event = NULL;
	LONG status = fn(
		process,
		LINDA_WINE_MAKE_PROCESS_SYSTEM,
		&shutdown_event,
		(ULONG)sizeof(shutdown_event)
	);
	if (status != 0) {
		return NULL;
	}
	return shutdown_event;
}

static inline HANDLE linda_wine_make_process_system(void) {
	return linda_wine_mark_process_system(GetCurrentProcess());
}

static inline bool linda_wine_find_process(HANDLE snapshot, DWORD pid, PROCESSENTRY32W *entry) {
	entry->dwSize = sizeof(*entry);
	for (BOOL more = Process32FirstW(snapshot, entry); more; more = Process32NextW(snapshot, entry)) {
		if (entry->th32ProcessID == pid) {
			return true;
		}
	}
	return false;
}

/* When Wine's loader can't run a helper itself, it runs `start.exe /exec helper.exe`. Proton 10 and 11
 * do that with our 64-bit helpers. start.exe waits for the helper as an ordinary process while the
 * helper waits for the last ordinary process to exit, so neither ever ends and Steam shows the game as
 * still running. Mark start.exe as a system process as well, and a start.exe that started that one.
 * Ending it isn't an option, because its job object would take the helper with it. */
static inline void linda_wine_make_launcher_system(void) {
	HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
	if (snapshot == INVALID_HANDLE_VALUE) {
		return;
	}
	PROCESSENTRY32W entry;
	DWORD pid = GetCurrentProcessId();
	/* Process IDs are reused, so the chain of parents could be a circle. Its length is limited. */
	for (int depth = 0; depth < 8 && linda_wine_find_process(snapshot, pid, &entry); depth++) {
		pid = entry.th32ParentProcessID;
		if (!pid || !linda_wine_find_process(snapshot, pid, &entry) ||
			_wcsicmp(entry.szExeFile, L"start.exe") != 0) {
			break;
		}
		HANDLE process = OpenProcess(PROCESS_SET_INFORMATION, FALSE, pid);
		if (!process) {
			break;
		}
		HANDLE shutdown_event = linda_wine_mark_process_system(process);
		if (shutdown_event) {
			CloseHandle(shutdown_event);
		}
		CloseHandle(process);
	}
	CloseHandle(snapshot);
}

#endif /* LINDA_WINE_SYS_H */
