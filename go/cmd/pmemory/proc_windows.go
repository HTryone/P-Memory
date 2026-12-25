//go:build windows

package main

import "syscall"

// detachedProcess is DETACHED_PROCESS: the child gets no console at all.
// Without it the service inherits the caller's console, and the console
// window (e.g. the startup .cmd window) can never close while it runs.
const detachedProcess = 0x00000008

// detachedProcAttr keeps the started service windowless and console-free.
func detachedProcAttr() *syscall.SysProcAttr {
	return &syscall.SysProcAttr{HideWindow: true, CreationFlags: syscall.CREATE_NEW_PROCESS_GROUP | detachedProcess}
}
