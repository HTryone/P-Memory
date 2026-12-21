//go:build windows

package main

import "syscall"

// detachedProcAttr keeps the started service windowless.
func detachedProcAttr() *syscall.SysProcAttr {
	return &syscall.SysProcAttr{HideWindow: true}
}
