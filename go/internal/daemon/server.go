package daemon

import (
	"crypto/hmac"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/client"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

const maxLocal = 32 * 1024 * 1024

// Server is the daemon's local HTTP API on 127.0.0.1: the hooks, the local MCP tools and the CLI's routes.
type Server struct {
	d     *Daemon
	Key   string
	URL   string
	hosts map[string]bool
	ln    net.Listener
	mux   *http.ServeMux
	srv   *http.Server
}

func Listen(d *Daemon, port int) (*Server, error) {
	key, err := client.EnsureKey(d.Home)
	if err != nil {
		return nil, err
	}
	ln, err := net.Listen("tcp", fmt.Sprintf("127.0.0.1:%d", port))
	if err != nil {
		return nil, platform.Errorf("invalid_input", "Another daemon may be running: pastor status, or pick another --port.",
			"cannot listen on 127.0.0.1:%d: %v", port, err)
	}
	p := ln.Addr().(*net.TCPAddr).Port
	s := &Server{d: d, Key: key, URL: fmt.Sprintf("http://127.0.0.1:%d", p), ln: ln,
		hosts: map[string]bool{fmt.Sprintf("127.0.0.1:%d", p): true, fmt.Sprintf("localhost:%d", p): true}}
	s.mux = s.routes()
	s.srv = &http.Server{Handler: s, ReadHeaderTimeout: 10 * time.Second, IdleTimeout: 60 * time.Second}
	return s, nil
}

func (s *Server) Serve() error {
	err := s.srv.Serve(s.ln)
	if errors.Is(err, http.ErrServerClosed) {
		return nil
	}
	return err
}

func (s *Server) Close() { s.srv.Close() }

// Watchdog ends the process when the daemon's state stays locked for longer than Stall, so a hook never waits
// on a stuck daemon for longer than its own limit; whatever supervises the daemon starts it again.
func Watchdog(d *Daemon, exit func(int)) {
	got := make(chan struct{}, 1)
	go func() {
		for !d.hub.stopped() {
			d.state.mu.Lock()
			d.state.mu.Unlock()
			got <- struct{}{}
			select {
			case <-d.hub.Stop:
				return
			case <-time.After(d.o.Stall / 4):
			}
		}
	}()
	for {
		select {
		case <-d.hub.Stop:
			return
		case <-got:
		case <-time.After(d.o.Stall):
			if !d.hub.stopped() {
				platform.Log("daemon.watchdog", "state", "stalled, exiting")
				exit(3)
				return
			}
		}
	}
}

func refusal(code, message, hint string) M { return M{"error": code, "message": message, "hint": hint} }

func (s *Server) refused(r *http.Request) (int, M) {
	if _, origin := r.Header["Origin"]; origin || !s.hosts[r.Host] {
		return 403, refusal("forbidden", "the daemon answers only local programs, not web pages",
			"Call it from this laptop at 127.0.0.1, without an Origin header.")
	}
	kind, _, _ := strings.Cut(r.Header.Get("Content-Type"), ";")
	if r.Method == "POST" && strings.ToLower(strings.TrimSpace(kind)) != "application/json" {
		return 415, refusal("invalid_input", "the daemon takes only application/json", "Send Content-Type: application/json.")
	}
	if !hmac.Equal([]byte(r.Header.Get(client.KeyHeader)), []byte(s.Key)) {
		return 401, refusal("unauthorized", "the daemon key is missing or wrong",
			"Send the "+client.KeyHeader+" header from PASTOR_HOME/"+client.KeyFile+", as pastor install sets the hooks and the MCP server to do.")
	}
	return 0, nil
}

func body(r *http.Request) M {
	raw, err := io.ReadAll(io.LimitReader(r.Body, maxLocal+1))
	if err != nil || len(raw) == 0 || len(raw) > maxLocal {
		return M{}
	}
	var out M
	if json.Unmarshal(raw, &out) != nil || out == nil {
		return M{}
	}
	return out
}

// routes are the daemon's local API: every hook, the CLI's routes and the local MCP tools, matched by method
// and path by the standard library. Everything that reaches them has passed refused.
func (s *Server) routes() *http.ServeMux {
	mux := http.NewServeMux()
	for route, hook := range Hooks {
		mux.HandleFunc(route, func(w http.ResponseWriter, r *http.Request) { s.hook(w, r, hook) })
	}
	mux.HandleFunc("GET /status", func(w http.ResponseWriter, r *http.Request) {
		status := s.d.Status()
		status["pid"], status["url"] = os.Getpid(), s.URL
		send(w, 200, status)
	})
	mux.HandleFunc("POST /takeover/stop", func(w http.ResponseWriter, r *http.Request) {
		answer, err := s.d.takeovers.Stop(str(body(r)["task"]))
		if err != nil {
			send(w, 404, errorBody(err))
			return
		}
		send(w, 200, answer)
	})
	mux.HandleFunc("POST /suggestions", func(w http.ResponseWriter, r *http.Request) {
		status, answer := s.d.Suggestions(body(r))
		send(w, status, answer)
	})
	mux.HandleFunc("POST /sharing", func(w http.ResponseWriter, r *http.Request) {
		status, answer := s.d.Sharing(body(r))
		send(w, status, answer)
	})
	mux.HandleFunc("POST /doctor", func(w http.ResponseWriter, r *http.Request) {
		send(w, 200, s.d.Doctor(str(body(r)["root"])))
	})
	mux.HandleFunc("POST /local/{tool}", func(w http.ResponseWriter, r *http.Request) {
		status, answer := s.local(r.PathValue("tool"), body(r))
		send(w, status, answer)
	})
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		send(w, 404, refusal("not_found", fmt.Sprintf("no route %s %s", r.Method, r.URL.Path),
			"See Daemon local API in spec/reference/CONTRACT.python.md."))
	})
	return mux
}

func (s *Server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if status, refused := s.refused(r); refused != nil {
		platform.Log("daemon.refused", "route", r.URL.Path, "status", status, "error", refused["error"])
		w.Header().Set("Connection", "close")
		send(w, status, refused)
		return
	}
	s.mux.ServeHTTP(w, r)
}

func (s *Server) local(tool string, in M) (status int, answer any) {
	defer func() {
		if p := recover(); p != nil {
			platform.Log("daemon.local_failed", "route", "/local/"+tool, "error", fmt.Sprint(p))
			status, answer = 500, refusal("internal_error", "the daemon failed on this call", "The daemon log has the details.")
		}
	}()
	return handleLocal(s.d, tool, in)
}

func (s *Server) hook(w http.ResponseWriter, r *http.Request, hook Hook) {
	began := time.Now()
	query := map[string]string{}
	for k, v := range r.URL.Query() {
		query[k] = v[len(v)-1]
	}
	in := body(r)
	if sid := query["session"]; sid != "" && str(in["session_id"]) == "" {
		in["session_id"] = sid
	}
	req := Request{Query: query, Body: in, Done: r.Context().Done()}
	reply, err := s.safeHook(hook, req)
	if err != nil {
		platform.Log("daemon.hook_failed", "route", r.URL.Path, "error", err.Error())
		reply = Reply{Body: hook.Nothing}
	}
	written := send(w, 200, reply.Body)
	if len(reply.entries) > 0 {
		if written {
			s.d.delivered(reply.session, reply.entries, reply.via)
		} else {
			s.d.state.GiveBack(reply.entries)
		}
	}
	platform.Log("daemon.hook", "route", r.URL.Path, "harness", query["harness"], "session", in["session_id"],
		"tool", in["tool_name"], "subagent", in["agent_id"] != nil, "ms", float64(time.Since(began).Microseconds())/1000)
}

func (s *Server) safeHook(hook Hook, req Request) (reply Reply, err error) {
	defer func() {
		if p := recover(); p != nil {
			err = fmt.Errorf("the hook failed: %v", p)
		}
	}()
	return hook.Answer(s.d, req)
}

func send(w http.ResponseWriter, status int, payload any) bool {
	var raw []byte
	if text, ok := payload.(string); ok {
		raw = []byte(text)
		w.Header().Set("Content-Type", "text/plain; charset=utf-8")
	} else {
		raw, _ = json.Marshal(payload)
		w.Header().Set("Content-Type", "application/json")
	}
	w.Header().Set("Content-Length", fmt.Sprint(len(raw)))
	w.WriteHeader(status)
	_, err := w.Write(raw)
	if f, ok := w.(http.Flusher); ok && err == nil {
		f.Flush()
	}
	return err == nil
}

func errorBody(err error) M {
	var pe *platform.Error
	if errors.As(err, &pe) {
		return M{"error": pe.Code, "message": pe.Message, "hint": pe.Hint}
	}
	return refusal("internal_error", err.Error(), "")
}
