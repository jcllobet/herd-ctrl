package daemon

import (
	"cmp"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"

	"github.com/jcllobet/pastor-ai/go/internal/adapters"
	"github.com/jcllobet/pastor-ai/go/internal/client"
	"github.com/jcllobet/pastor-ai/go/internal/guard"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

const (
	forksAtOnce   = 2
	maxAnswer     = 3800
	maxEntries    = 100_000
	maxUnreadable = 1000
)

// unanswerable is a question the daemon will not let a fork answer; its message is the reason the asker sees.
type unanswerable struct{ reason string }

func (u *unanswerable) Error() string { return u.reason }

func repository(folder string) bool {
	if _, err := os.Lstat(filepath.Join(folder, ".git")); err == nil {
		return true
	}
	head, err1 := os.Stat(filepath.Join(folder, "HEAD"))
	objects, err2 := os.Stat(filepath.Join(folder, "objects"))
	return err1 == nil && err2 == nil && head.Mode().IsRegular() && objects.IsDir()
}

// unreadable lists what a fork may not read under root: ignored files, nested repositories, links, hard links,
// anything that is not a plain file, and the daemon's home.
func unreadable(root string, ignored []string, home string) ([]string, error) {
	found := map[string]bool{}
	for _, p := range ignored {
		found[filepath.Join(root, strings.TrimRight(p, "/"))] = true
	}
	if strings.HasPrefix(home, root+"/") {
		found[home] = true
	}
	folders, entries := []string{root}, 0
	for len(folders) > 0 {
		folder := folders[len(folders)-1]
		folders = folders[:len(folders)-1]
		listed, err := os.ReadDir(folder)
		if err != nil {
			found[folder] = true
			continue
		}
		if entries += len(listed); entries > maxEntries {
			return nil, &unanswerable{fmt.Sprintf("the work tree has more than %d files and folders to check", maxEntries)}
		}
		for _, e := range listed {
			p := filepath.Join(folder, e.Name())
			if found[p] {
				continue
			}
			if e.IsDir() {
				if repository(p) {
					found[p] = true
				} else {
					folders = append(folders, p)
				}
				continue
			}
			info, err := os.Lstat(p)
			if err != nil || !info.Mode().IsRegular() || links(info) > 1 {
				found[p] = true
			}
		}
	}
	if len(found) > maxUnreadable {
		return nil, &unanswerable{fmt.Sprintf("the work tree holds more than %d paths a fork may not read", maxUnreadable)}
	}
	out := make([]string, 0, len(found))
	for p := range found {
		out = append(out, p)
	}
	slices.Sort(out)
	return out, nil
}

func boundary(root, home string) (adapters.Boundary, error) {
	c, err := newCheckout(root)
	var ignored []string
	if err == nil {
		var s *snapStore
		if s, err = newStore(home, c); err == nil {
			ignored, err = s.ignored()
		}
	}
	if err != nil {
		return adapters.Boundary{}, &unanswerable{"the work tree's ignored files are unknown: " + err.Error()}
	}
	paths, err := unreadable(root, ignored, home)
	if err != nil {
		return adapters.Boundary{}, err
	}
	return adapters.Boundary{Root: root, Names: neverShare, Paths: paths}, nil
}

// Asked answers questions to this laptop's sessions from read-only forks, two at a time, so the working session
// never sees them.
type Asked struct {
	d      *Daemon
	mu     sync.Mutex
	taking map[string]bool
	slots  chan struct{}
}

func newAsked(d *Daemon) *Asked {
	return &Asked{d: d, taking: map[string]bool{}, slots: make(chan struct{}, forksAtOnce)}
}

func (a *Asked) take(s *Session, wake M) {
	ask := str(wake["ask"])
	a.mu.Lock()
	if a.taking[ask] {
		a.mu.Unlock()
		return
	}
	a.taking[ask] = true
	a.mu.Unlock()
	go a.answer(s, wake)
}

func (a *Asked) answer(s *Session, wake M) {
	ask := str(wake["ask"])
	a.slots <- struct{}{}
	reason, err := a.run(s, wake)
	<-a.slots
	a.mu.Lock()
	delete(a.taking, ask)
	a.mu.Unlock()
	var refused *Refused
	var failed *adapters.ForkFailed
	switch {
	case errors.Is(err, errHubUnreachable) || errors.As(err, &refused):
		platform.Log("ask.unanswered", "agent", s.Agent, "ask", ask, "error", err.Error())
	case errors.As(err, &failed):
		reason = failed.Reason
	case err != nil:
		platform.Log("ask.broke", "agent", s.Agent, "ask", ask, "error", err.Error())
		reason = "the asked daemon failed while answering"
	}
	if reason != "" {
		a.fail(s, ask, reason)
	}
}

func (a *Asked) refusal(s *Session) string {
	a.d.state.mu.Lock()
	harness, root, sid, transcript := s.Harness, s.Root, s.SessionID, s.Transcript
	a.d.state.mu.Unlock()
	if !adapters.Built(harness, "fork_ask") {
		return cmp.Or(harness, "this harness") + " cannot fork a session yet"
	}
	if a.d.listed(client.AnswersOffFile, root) {
		return a.d.Owner + " turned off answers from forks for this project"
	}
	if info, err := os.Stat(transcript); sid == "" || err != nil || !info.Mode().IsRegular() {
		return "the asked session has no transcript to fork"
	}
	return ""
}

func (a *Asked) boundary(s *Session) (adapters.Boundary, error) {
	a.d.state.mu.Lock()
	root, space, agent := s.Root, s.Space, s.Agent
	a.d.state.mu.Unlock()
	if root == "" {
		return adapters.Boundary{}, &unanswerable{agent + " registered outside a git work tree"}
	}
	if top := toplevel(root); top == "" || guard.Realpath(top) != root {
		return adapters.Boundary{}, &unanswerable{"the work tree " + agent + " registered in is gone"}
	}
	if a.d.hub.spaceAt(root) != space {
		return adapters.Boundary{}, &unanswerable{"the work tree " + agent + " registered in no longer has " + space + " as its origin"}
	}
	return boundary(root, guard.Realpath(a.d.Home))
}

func (a *Asked) fail(s *Session, ask, reason string) {
	status, _, err := a.d.hub.CallAs(s, "/v1/asks/"+ask+"/fail", M{"reason": reason}, 0)
	platform.Log("ask.failed", "agent", s.Agent, "ask", ask, "reason", reason, "status", status, "error", err)
}

// run takes the question's wake, reads it, claims it, and answers it from a fork that may read only the asked
// session's repository; it returns the reason when the question cannot be answered.
func (a *Asked) run(s *Session, wake M) (string, error) {
	ask, id := str(wake["ask"]), str(wake["wake"])
	hub := a.d.hub
	status, _, err := hub.CallAs(s, "/v1/wakes/"+id+"/ack", M{}, 0)
	if err != nil {
		return "", err
	}
	if status != 200 {
		platform.Log("ask.dropped", "agent", s.Agent, "ask", ask, "step", "ack", "status", status)
		return "", nil
	}
	status, shown, err := hub.CallAs(s, "/v1/asks/"+ask, nil, 0)
	if err != nil {
		return "", err
	}
	if status != 200 {
		platform.Log("ask.dropped", "agent", s.Agent, "ask", ask, "step", "read", "status", status)
		return "", nil
	}
	if refused := a.refusal(s); refused != "" {
		return refused, nil
	}
	status, claimed, err := hub.CallAs(s, "/v1/wakes/"+id+"/claim", M{}, 0)
	if err != nil {
		return "", err
	}
	if status != 200 || claimed == nil {
		platform.Log("ask.dropped", "agent", s.Agent, "ask", ask, "step", "claim", "status", status)
		return "", nil
	}
	q := obj(shown)
	prompt := adapters.ForkPrompt(a.d.Owner, str(q["asker"]), str(q["repo"]), str(q["text"]))
	fence, err := a.boundary(s)
	if reason := unanswered(err); reason != "" || err != nil {
		return reason, filterUnanswerable(err)
	}
	a.d.state.mu.Lock()
	identity := adapters.Identity{SessionID: s.SessionID, Cwd: fence.Root, Transcript: s.Transcript}
	a.d.state.mu.Unlock()
	platform.Log("ask.fork", "agent", s.Agent, "ask", ask, "unreadable", len(fence.Paths))
	text, err := adapters.ForkAsk(identity, prompt, a.d.o.Fork, fence)
	if err != nil {
		return "", err
	}
	after, err := a.boundary(s)
	if reason := unanswered(err); reason != "" || err != nil {
		return reason, filterUnanswerable(err)
	}
	for _, p := range after.Paths {
		if !slices.Contains(fence.Paths, p) {
			return "the work tree changed while the fork ran, so the answer was withheld", nil
		}
	}
	if holdsSecret(text) {
		return "the answer held text shaped like a secret, so it was withheld", nil
	}
	status, _, err = hub.CallAs(s, "/v1/asks/"+ask+"/answer", M{"text": platform.Truncate(text, maxAnswer)}, 0)
	platform.Log("ask.answered", "agent", s.Agent, "ask", ask, "status", status)
	return "", err
}

func unanswered(err error) string {
	var u *unanswerable
	if errors.As(err, &u) {
		return u.reason
	}
	return ""
}

func filterUnanswerable(err error) error {
	var u *unanswerable
	if errors.As(err, &u) {
		return nil
	}
	return err
}
