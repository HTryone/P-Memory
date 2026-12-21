//go:build !windows

package main

import "syscall"

// detachedProcAttr starts the service in its own session on Unix-like systems.
func detachedProcAttr() *syscall.SysProcAttr {
	return &syscall.SysProcAttr{Setsid: true}
}
