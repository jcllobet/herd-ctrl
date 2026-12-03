package client

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"syscall"
	"time"
)

// Down is the error a command prints when no daemon answers.
type Down struct{ URL string }

func (d *Down) Error() string { return "no Pastor daemon answers at " + d.URL }

func (d *Down) Hint() string {
	return "Start it with pastor daemon --hub URL --owner NAME, or pass --daemon URL."
}

func key() string { return ReadKey(KeyPath(Home())) }

func printed(raw []byte, out io.Writer, indent bool) {
	var v any
	if json.Unmarshal(raw, &v) != nil {
		out.Write(raw)
		return
	}
	var b bytes.Buffer
	enc := json.NewEncoder(&b)
	enc.SetEscapeHTML(false)
	if indent {
		enc.SetIndent("", " ")
	}
	enc.Encode(v)
	out.Write(b.Bytes())
}

func exit(status int) int {
	if status < 300 {
		return 0
	}
	return 1
}

// Send sends a message as this laptop's owner, from a terminal.
func Send(daemon string, arguments map[string]any, stdout io.Writer) (int, error) {
	url := DaemonURL(daemon)
	cwd, _ := os.Getwd()
	body, _ := json.Marshal(map[string]any{"caller": map[string]any{"terminal": true, "cwd": cwd}, "arguments": arguments})
	status, raw, err := Call(url, "POST", "/local/pastor_send", body, key(), 20*time.Second)
	if err != nil {
		return 1, &Down{url}
	}
	printed(raw, stdout, false)
	return exit(status), nil
}

func Status(daemon string, stdout io.Writer) (int, error) {
	url := DaemonURL(daemon)
	status, raw, err := Call(url, "GET", "/status", nil, key(), 3*time.Second)
	if err != nil {
		return 1, &Down{url}
	}
	printed(raw, stdout, true)
	return exit(status), nil
}

// Stop ends this laptop's daemon and waits until it no longer answers.
func Stop(daemon string, stdout, stderr io.Writer) (int, error) {
	url := DaemonURL(daemon)
	_, raw, err := Call(url, "GET", "/status", nil, key(), 3*time.Second)
	if err != nil {
		fmt.Fprintf(stdout, "{\"stopped\": null, \"note\": %q}\n", "no daemon answers at "+url)
		return 0, nil
	}
	var running struct{ Pid int }
	if json.Unmarshal(raw, &running) != nil || running.Pid <= 1 {
		return 1, fmt.Errorf("the daemon at %s did not say its pid; stop it from its terminal", url)
	}
	if err := syscall.Kill(running.Pid, syscall.SIGTERM); err != nil {
		return 1, err
	}
	for i := 0; i < 50; i++ {
		if _, _, err := Call(url, "GET", "/status", nil, key(), 500*time.Millisecond); err != nil {
			fmt.Fprintf(stdout, "{\"stopped\": %d}\n", running.Pid)
			return 0, nil
		}
		time.Sleep(100 * time.Millisecond)
	}
	fmt.Fprintf(stderr, "{\"stopped\": null, \"note\": \"pid %d is still answering\"}\n", running.Pid)
	return 1, nil
}

// TakeoverStop hands back a teammate's task this laptop's takeover session works on.
func TakeoverStop(daemon, task string, stdout io.Writer) (int, error) {
	return post(daemon, "/takeover/stop", map[string]any{"task": task}, stdout)
}

// Suggestions lists, accepts or declines suggestions on a repository as the person, never as an agent.
func Suggestions(daemon string, request map[string]any, stdout io.Writer) (int, error) {
	return post(daemon, "/suggestions", request, stdout)
}

func post(daemon, path string, body map[string]any, stdout io.Writer) (int, error) {
	url := DaemonURL(daemon)
	raw, _ := json.Marshal(body)
	status, answer, err := Call(url, "POST", path, raw, key(), 20*time.Second)
	if err != nil {
		return 1, &Down{url}
	}
	printed(answer, stdout, false)
	return exit(status), nil
}
