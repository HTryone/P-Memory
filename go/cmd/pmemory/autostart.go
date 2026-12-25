package main

import (
	"encoding/binary"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"unicode/utf16"
)

// autostartEntryName is the file created inside the user startup folder.
// It is a .vbs launcher so Windows runs it with wscript.exe without opening
// a console window (the old .cmd entry flashed a black console at every
// login, and the service kept that console alive because it inherited it).
const autostartEntryName = "P-Memory.vbs"

// autostartLegacyEntryName is the old .cmd entry written by older builds.
const autostartLegacyEntryName = "P-Memory.cmd"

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

// autostartLegacyEntryPath returns the old .cmd startup entry path.
func autostartLegacyEntryPath() (string, error) {
	folder, err := startupFolder()
	if err != nil {
		return "", err
	}
	return filepath.Join(folder, autostartLegacyEntryName), nil
}

// autostartScript returns the VBScript startup launcher. Window style 0 runs
// "pmemory-go.exe service start" hidden; bWaitOnReturn=False returns at once.
func autostartScript(executable, root string) string {
	command := vbsQuote(vbsQuote(executable) + " service start")
	return "' P-Memory auto start entry. Remove with: pmemory-go service autostart off\r\n" +
		"Option Explicit\r\n" +
		"Dim shell\r\n" +
		"Set shell = CreateObject(\"WScript.Shell\")\r\n" +
		"shell.CurrentDirectory = " + vbsQuote(root) + "\r\n" +
		"shell.Run " + command + ", 0, False\r\n"
}

// vbsQuote returns s as a VBScript string literal.
func vbsQuote(s string) string {
	return `"` + strings.ReplaceAll(s, `"`, `""`) + `"`
}

// encodeAutostartScript encodes the script as UTF-16LE with a BOM, the
// encoding WScript reads reliably for non-ASCII paths.
func encodeAutostartScript(script string) []byte {
	units := utf16.Encode([]rune(script))
	out := make([]byte, 2+len(units)*2)
	out[0], out[1] = 0xFF, 0xFE
	for i, unit := range units {
		binary.LittleEndian.PutUint16(out[2+i*2:], unit)
	}
	return out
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
	script := autostartScript(executable, root)
	if err := os.WriteFile(path, encodeAutostartScript(script), 0o600); err != nil {
		fmt.Fprintln(os.Stderr, "autostart enable failed:", err)
		return 1
	}
	// Drop the old .cmd entry: it would still run at login and flash a
	// console window even though the new .vbs entry exists.
	if legacy, lerr := autostartLegacyEntryPath(); lerr == nil {
		_ = os.Remove(legacy)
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
	removed := false
	for _, candidate := range []string{path, mustLegacyEntryPath()} {
		if candidate == "" {
			continue
		}
		if err := os.Remove(candidate); err == nil {
			removed = true
		} else if !os.IsNotExist(err) {
			fmt.Fprintln(os.Stderr, "autostart disable failed:", err)
			return 1
		}
	}
	if !removed {
		fmt.Println("autostart already disabled")
		return 0
	}
	fmt.Println("autostart disabled:", path)
	return 0
}

func mustLegacyEntryPath() string {
	path, err := autostartLegacyEntryPath()
	if err != nil {
		return ""
	}
	return path
}

// autostartStatus reports whether the startup entry exists.
func autostartStatus() int {
	path, err := autostartEntryPath()
	if err != nil {
		fmt.Fprintln(os.Stderr, "autostart status failed:", err)
		return 1
	}
	if _, err := os.Stat(path); err == nil {
		fmt.Println("autostart=enabled")
		fmt.Println("entry:", path)
		return 0
	} else if !os.IsNotExist(err) {
		fmt.Fprintln(os.Stderr, "autostart status failed:", err)
		return 1
	}
	if legacy := mustLegacyEntryPath(); legacy != "" {
		if _, err := os.Stat(legacy); err == nil {
			fmt.Println("autostart=enabled")
			fmt.Println("entry:", legacy)
			return 0
		}
	}
	fmt.Println("autostart=disabled")
	return 1
}
