package main

import (
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
)

// autostartEntryName is the file created inside the user startup folder.
const autostartEntryName = "P-Memory.cmd"

// startupFolder returns the per-user startup folder path.
func startupFolder() (string, error) {
	if runtime.GOOS != "windows" {
		return "", fmt.Errorf("autostart via startup folder is only supported on Windows")
	}
	appData := os.Getenv("APPDATA")
	if strings.TrimSpace(appData) == "" {
		return "", fmt.Errorf("APPDATA is not set")
	}
	folder := filepath.Join(appData, "Microsoft", "Windows", "Start Menu", "Programs", "Startup")
	if err := os.MkdirAll(folder, 0o700); err != nil {
		return "", err
	}
	return folder, nil
}

// autostartEntryPath returns the full path of the startup entry.
func autostartEntryPath() (string, error) {
	folder, err := startupFolder()
	if err != nil {
		return "", err
	}
	return filepath.Join(folder, autostartEntryName), nil
}

// autostartEnable writes the startup entry so the service starts on login.
func autostartEnable() int {
	executable, err := os.Executable()
	if err != nil {
		fmt.Fprintln(os.Stderr, "autostart enable failed:", err)
		return 1
	}
	executable, err = filepath.Abs(executable)
	if err != nil {
		fmt.Fprintln(os.Stderr, "autostart enable failed:", err)
		return 1
	}
	path, err := autostartEntryPath()
	if err != nil {
		fmt.Fprintln(os.Stderr, "autostart enable failed:", err)
		return 1
	}
	root := executableRoot()
	script := "@echo off\r\n" +
		"rem P-Memory auto start entry. Remove with: pmemory-go service autostart off\r\n" +
		"cd /d \"" + root + "\"\r\n" +
		"start \"\" /b /min \"" + executable + "\" service start\r\n"
	if err := os.WriteFile(path, []byte(script), 0o600); err != nil {
		fmt.Fprintln(os.Stderr, "autostart enable failed:", err)
		return 1
	}
	fmt.Println("autostart enabled:", path)
	fmt.Println("binary:", executable)
	fmt.Println("workdir:", root)
	return 0
}

// autostartDisable removes the startup entry.
func autostartDisable() int {
	path, err := autostartEntryPath()
	if err != nil {
		fmt.Fprintln(os.Stderr, "autostart disable failed:", err)
		return 1
	}
	if err := os.Remove(path); err != nil {
		if os.IsNotExist(err) {
			fmt.Println("autostart already disabled")
			return 0
		}
		fmt.Fprintln(os.Stderr, "autostart disable failed:", err)
		return 1
	}
	fmt.Println("autostart disabled:", path)
	return 0
}

// autostartStatus reports whether the startup entry exists.
func autostartStatus() int {
	path, err := autostartEntryPath()
	if err != nil {
		fmt.Fprintln(os.Stderr, "autostart status failed:", err)
		return 1
	}
	if _, err := os.Stat(path); err != nil {
		if os.IsNotExist(err) {
			fmt.Println("autostart=disabled")
			return 1
		}
		fmt.Fprintln(os.Stderr, "autostart status failed:", err)
		return 1
	}
	fmt.Println("autostart=enabled")
	fmt.Println("entry:", path)
	return 0
}
