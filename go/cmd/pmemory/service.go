package main

import (
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

func runService(args []string) int {
	if len(args) == 0 {
		fmt.Fprintln(os.Stderr, "usage: pmemory-go service <start|stop|status|backup|verify-backup|restore-backup|autostart>")
		return 2
	}
	root := executableRoot()
	executable, err := os.Executable()
	if err != nil {
		fmt.Fprintln(os.Stderr, "resolve executable failed:", err)
		return 1
	}
	command := args[0]
	switch command {
	case "start":
		return runServiceStart(executable)
	case "stop":
		return runServiceStop(root)
	case "status":
		return runServiceStatus(root)
	case "backup", "verify-backup", "restore-backup":
		return runServiceBackup(executable, command, args[1:])
	case "autostart":
		return runServiceAutostart(args[1:])
	default:
		fmt.Fprintln(os.Stderr, "unknown service action:", command)
		return 2
	}
}

// runServiceAutostart toggles the login startup entry.
func runServiceAutostart(args []string) int {
	action := ""
	if len(args) > 0 {
		action = strings.ToLower(strings.TrimSpace(args[0]))
	}
	switch action {
	case "on", "enable":
		return autostartEnable()
	case "off", "disable":
		return autostartDisable()
	case "status", "":
		return autostartStatus()
	default:
		fmt.Fprintln(os.Stderr, "usage: pmemory-go service autostart <on|off|status>")
		return 2
	}
}

func runServiceStart(executable string) int {
	arguments := []string{executable}
	if addr := lastUsedAddr(executableRoot()); addr != "" {
		arguments = []string{executable, "--addr", addr}
	}
	devNull, err := os.OpenFile(os.DevNull, os.O_RDWR, 0)
	if err != nil {
		fmt.Fprintln(os.Stderr, "start failed:", err)
		return 1
	}
	defer devNull.Close()
	process, err := os.StartProcess(executable, arguments, &os.ProcAttr{
		Files: []*os.File{devNull, devNull, devNull},
		Sys:   detachedProcAttr(),
	})
	if err != nil {
		fmt.Fprintln(os.Stderr, "start failed:", err)
		return 1
	}
	fmt.Println("started pid=", process.Pid)
	return 0
}

func runServiceStop(root string) int {
	pidPath := filepath.Join(root, "run", "server.pid")
	raw, err := os.ReadFile(pidPath)
	if err != nil {
		fmt.Fprintln(os.Stderr, "stop failed:", err)
		return 1
	}
	process, err := os.FindProcess(pidFromText(string(raw)))
	if err != nil {
		fmt.Fprintln(os.Stderr, "stop failed:", err)
		return 1
	}
	if err := process.Signal(os.Interrupt); err != nil {
		if err := process.Kill(); err != nil {
			fmt.Fprintln(os.Stderr, "stop failed:", err)
			return 1
		}
	}
	_ = os.Remove(pidPath)
	fmt.Println("stopped")
	return 0
}

func runServiceStatus(root string) int {
	response, err := http.Get("http://" + serviceAddr(root) + "/healthz")
	if err != nil {
		fmt.Println("status=stopped")
		return 1
	}
	defer response.Body.Close()
	payload := map[string]any{}
	if err := json.NewDecoder(response.Body).Decode(&payload); err != nil {
		fmt.Println("status=unhealthy")
		return 1
	}
	payload["status"] = "running"
	raw, _ := json.Marshal(payload)
	fmt.Println(string(raw))
	return 0
}

// lastUsedAddr returns the listen address recorded by the previous run so
// that a restarted service keeps the same port.
func lastUsedAddr(root string) string {
	raw, err := os.ReadFile(filepath.Join(root, "run", "server.addr"))
	if err != nil {
		return ""
	}
	addr := strings.TrimSpace(string(raw))
	if addr == "" || !strings.Contains(addr, ":") {
		return ""
	}
	return addr
}

// serviceAddr returns the address the service is expected to listen on.
func serviceAddr(root string) string {
	if addr := lastUsedAddr(root); addr != "" {
		return addr
	}
	return "127.0.0.1:8787"
}

func runServiceBackup(executable, command string, args []string) int {
	root := executableRoot()
	var arguments []string
	switch command {
	case "backup":
		arguments = []string{"backup", "create", "--root", root}
	case "verify-backup":
		file := backupArgument(args, "--file")
		if file == "" {
			fmt.Fprintln(os.Stderr, "verify-backup requires --file <backup>")
			return 2
		}
		arguments = []string{"backup", "verify", "--root", root, "--file", file}
	case "restore-backup":
		file := backupArgument(args, "--file")
		if file == "" {
			fmt.Fprintln(os.Stderr, "restore-backup requires --file <backup>")
			return 2
		}
		arguments = []string{"backup", "restore", "--root", root, "--file", file}
		if confirm := backupArgument(args, "--confirm-phrase"); confirm != "" {
			arguments = append(arguments, "--confirm-phrase", confirm)
		}
	}
	child := exec.Command(executable, arguments...)
	child.Stdout = os.Stdout
	child.Stderr = os.Stderr
	child.Dir = root
	if err := child.Run(); err != nil {
		return 1
	}
	return 0
}

func backupArgument(args []string, name string) string {
	for index, value := range args {
		if value == name && index+1 < len(args) {
			return args[index+1]
		}
	}
	return ""
}

func pidFromText(value string) int {
	number := 0
	for _, char := range value {
		if char < '0' || char > '9' {
			break
		}
		number = number*10 + int(char-'0')
	}
	return number
}
