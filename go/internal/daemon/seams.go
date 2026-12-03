package daemon

import (
	"cmp"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/adapters"
	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/guard"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/regions"
)

const (
	hookDefault = 0.9
	hookMax     = 1.5
	pushCheck   = 10 * time.Second
	pushFiles   = 50
	pullFirst   = "Pastor: origin/main has a change to %s that this checkout does not have yet (commit %s). The part you are editing is yours now, so nobody else will change it: pull first with git pull --rebase --autostash, then make this edit again."
	lostText    = "Pastor: %s, so this session no longer controls it, and this part of the file is that task's work. Your edits since its last snapshot were posted to the task as late work. Edit something else, or claim or resume a task."
	pausedText  = "Pastor: %s. Pastor takes the task back for this session if this session paused it; otherwise claim or resume a task with pastor_task before you edit again."
	pushHeld    = "Pastor refused this push: %s is %s task %s \"%s\" (%s) until its change is on origin/main. Take that change out of your commits, or wait for it to land and rebase, then push again."
	pushMoved   = "Pastor refused this push: %s, and %s is that task's work. Its new controller carries it on."
	dropsText   = "Pastor refused this push: it would remove commits that are on %s's main, and with them other people's work. Pull them with git pull --rebase, then push without --force."
	unreadText  = "Pastor refused this push: git could not compare it with %s's main."
	uncheckText = "Pastor refused this push: the hub refused to check it (%s)."
	heldText    = "Pastor: %s is %s task %s \"%s\" (%s) until its change is on origin/main. Edit another part of the file, or wait and try again later."
)

// hookSeconds is how long the edit hook waits for the hub, PASTOR_INTENT_S: Claude Code stops it at 2 s.
func hookSeconds() (time.Duration, error) {
	text := os.Getenv("PASTOR_INTENT_S")
	value := hookDefault
	if text != "" {
		var err error
		if value, err = strconv.ParseFloat(text, 64); err != nil {
			value = 0
		}
	}
	if value <= 0 || value > hookMax {
		return 0, platform.Errorf("invalid_input", fmt.Sprintf("Unset it for the default of %v s: Claude Code stops the edit hook at 2 s.", hookDefault),
			"PASTOR_INTENT_S must be more than 0 and at most %v seconds, got %q", hookMax, text)
	}
	return time.Duration(value * float64(time.Second)), nil
}

// projectRoot is the top of the work tree around cwd, spelled through cwd's own path.
func projectRoot(cwd string) string {
	info, err := os.Stat(cwd)
	if err != nil || !info.IsDir() {
		return cwd
	}
	top := toplevel(cwd)
	if top == "" {
		return cwd
	}
	rel, err := filepath.Rel(top, guard.Realpath(cwd))
	if err != nil || rel == "." {
		return filepath.Clean(cwd)
	}
	up := strings.Repeat("../", len(strings.Split(rel, string(filepath.Separator))))
	return filepath.Clean(filepath.Join(cwd, up))
}

func parts[T any](items []T) [][]T {
	var out [][]T
	for at := 0; at < len(items); at += pushFiles {
		out = append(out, items[at:min(at+pushFiles, len(items))])
	}
	return out
}

func how(blocked M) string {
	if obj(blocked["holder"])["state"] == "parked" {
		return "parked on"
	}
	return "held by"
}

func heldLine(format string, b M) string {
	h := obj(b["holder"])
	return fmt.Sprintf(format, regions.Label(str(b["file"]), str(b["region"])), how(b), str(h["task"]), str(h["note"]), str(h["agent"]))
}

// Guard asks the hub for the regions an edit changes before it runs, and checks pushes to main.
type Guard struct {
	d     *Daemon
	mu    sync.Mutex
	roots map[string]string
}

func newGuard(d *Daemon) *Guard {
	return &Guard{d: d, roots: map[string]string{}}
}

func (g *Guard) root(cwd string) string {
	g.mu.Lock()
	r, ok := g.roots[cwd]
	g.mu.Unlock()
	if ok {
		return r
	}
	r = projectRoot(cwd)
	g.mu.Lock()
	g.roots[cwd] = r
	g.mu.Unlock()
	return r
}

// PreTool answers an edit tool call: {} lets it go, else the refusal the agent reads.
func (g *Guard) PreTool(s *Session, tool string, input map[string]any) map[string]any {
	g.d.state.mu.Lock()
	cwd := s.Cwd
	g.d.state.mu.Unlock()
	if cwd == "" || !guard.IsEdit(tool) {
		return map[string]any{}
	}
	if late := g.d.work.PastGrace(s); late != "" {
		return adapters.Intent(late)
	}
	if outside := g.outsideClone(s, input); outside != "" {
		return adapters.Intent(outside)
	}
	root := g.root(cwd)
	found, err := guard.EditRegions(tool, input, root, cwd)
	if err != nil {
		platform.Log("intent.unchecked", "agent", s.Agent, "tool", tool, "error", err.Error())
		return map[string]any{}
	}
	var edits []M
	var files []string
	for file := range found {
		files = append(files, file)
	}
	sort.Strings(files)
	for _, file := range files {
		edits = append(edits, M{"file": file, "regions": found[file]})
	}
	if len(edits) == 0 {
		return map[string]any{}
	}
	claims := g.d.work.Held(s)
	if len(claims) == 0 {
		claims = g.d.work.Paused(s)
	}
	var reason string
	if len(claims) > 0 {
		reason, err = g.ask(s, root, claims[0].task, claims[0].held, edits)
	} else {
		reason, err = g.check(s, edits)
	}
	if errors.Is(err, errHubUnreachable) {
		platform.Log("intent.unchecked", "agent", s.Agent, "files", files)
		return map[string]any{}
	}
	platform.Log("intent.reply", "agent", s.Agent, "files", files, "denied", reason != "")
	return adapters.Intent(reason)
}

func (g *Guard) outsideClone(s *Session, input map[string]any) string {
	target, _ := input["file_path"].(string)
	if target == "" {
		target, _ = input["notebook_path"].(string)
	}
	g.d.state.mu.Lock()
	takeover, root, cwd := s.Takeover, s.Root, s.Cwd
	g.d.state.mu.Unlock()
	if takeover == "" || root == "" || target == "" {
		return ""
	}
	clone := guard.Realpath(root)
	if !filepath.IsAbs(target) {
		target = filepath.Join(cwd, target)
	}
	p := guard.Realpath(target)
	if p == clone || strings.HasPrefix(p, clone+string(filepath.Separator)) {
		return ""
	}
	return "Pastor: this takeover session works only in its own clone, " + clone + ". Edit files there."
}

func (g *Guard) call(s *Session, path string, body any, timeout time.Duration) (int, M, error) {
	if timeout == 0 {
		timeout = g.d.o.Intent
	}
	status, answer, err := g.d.hub.Answer(s, path, body, timeout)
	if err != nil {
		return 0, nil, err
	}
	m := obj(answer)
	if m == nil {
		m = M{}
	}
	return status, m, nil
}

func messageOr(body M, status int) string {
	if m := str(body["message"]); m != "" {
		return m
	}
	return strconv.Itoa(status)
}

// ask requests the regions for the task the session holds, then tells it to pull first when origin/main has a
// change to them its checkout lacks.
func (g *Guard) ask(s *Session, root, task string, held *Held, edits []M) (string, error) {
	var files []string
	for _, e := range edits {
		files = append(files, str(e["file"]))
	}
	platform.Log("intent.request", "agent", s.Agent, "task", task, "files", files)
	claim := g.d.work.copyOf(held).Claim
	landed := map[string][]string{}
	for _, part := range parts(edits) {
		status, body, err := g.call(s, "/v1/intents/request", M{"task": task, "claim": claim, "edits": part}, 0)
		if err != nil {
			return "", err
		}
		if code := str(body["error"]); status == 409 && (code == "task_moved" || code == "claim_lost") {
			g.d.work.Submit(func() { g.d.work.lost(s, task, held) })
			if code == "task_moved" {
				return fmt.Sprintf(lostText, cmp.Or(str(body["message"]), "task "+task+" moved")), nil
			}
			return fmt.Sprintf(pausedText, cmp.Or(str(body["message"]), "task "+task+" is paused")), nil
		}
		if status >= 500 {
			platform.Log("intent.unchecked", "agent", s.Agent, "task", task, "status", status)
			return "", nil
		}
		if status != 200 {
			return "Pastor refused this edit: " + messageOr(body, status), nil
		}
		if body["granted"] != true {
			return str(body["reason"]), nil
		}
		for file, commits := range obj(body["landed"]) {
			for _, c := range list(commits) {
				landed[file] = append(landed[file], str(c))
			}
		}
	}
	head := guard.Resolve(root, "HEAD")
	g.d.work.update(s, task, held, func(h *Held) {
		h.Checked = false
		bases := map[string]string{}
		for k, v := range h.Bases {
			bases[k] = v
		}
		for _, e := range edits {
			for _, r := range e["regions"].([]string) {
				if _, ok := bases[regions.Label(str(e["file"]), r)]; !ok {
					bases[regions.Label(str(e["file"]), r)] = head
				}
			}
		}
		h.Bases = bases
	})
	if commit := guard.BehindNow(root, files, landed); commit != "" {
		return fmt.Sprintf(pullFirst, strings.Join(files, ", "), commit[:min(12, len(commit))]), nil
	}
	return "", nil
}

// check asks whether a session that holds no task may edit: only a region nobody holds, and never a moved
// task's work.
func (g *Guard) check(s *Session, edits []M) (string, error) {
	former := g.d.work.Former(s)
	var blocked []M
	for _, part := range parts(edits) {
		status, answer, err := g.call(s, "/v1/intents/check", M{"tasks": []any{}, "former": former, "edits": part}, 0)
		if err != nil {
			return "", err
		}
		if status >= 500 {
			platform.Log("intent.unchecked", "agent", s.Agent, "status", status)
			return "", nil
		}
		if status != 200 {
			return "Pastor refused this edit: " + messageOr(answer, status), nil
		}
		for _, b := range list(answer["blocked"]) {
			blocked = append(blocked, obj(b))
		}
	}
	for _, b := range blocked {
		if str(b["moved"]) != "" {
			return fmt.Sprintf(lostText, str(b["moved"])), nil
		}
	}
	if len(blocked) == 0 {
		return "", nil
	}
	return heldLine(heldText, blocked[0]), nil
}

// PrePush checks a push for the git pre-push hook: it is refused when it would drop commits from main, when git
// cannot compare it, or when it changes a region another task holds or parked, or a moved task's work.
func (g *Guard) PrePush(root, remote string, updates []M) M {
	root = guard.Realpath(root)
	target := "refs/heads/main"
	if out, ok := guard.Git(root, "symbolic-ref", "-q", "refs/remotes/"+remote+"/HEAD"); ok && strings.TrimSpace(out) != "" {
		name := strings.TrimSpace(out)
		target = "refs/heads/" + name[strings.LastIndex(name, "/")+1:]
	}
	wanted := map[string]map[string]bool{}
	for _, u := range updates {
		if str(u["remote_ref"]) != target {
			continue
		}
		tip, there := sha(str(u["local_sha"])), sha(str(u["remote_sha"]))
		if there != "" {
			if _, ok := guard.Git(root, "merge-base", "--is-ancestor", there, tip); tip == "" || !ok {
				return M{"refused": []string{fmt.Sprintf(dropsText, remote)}}
			}
		}
		if tip == "" {
			continue
		}
		found, ok := guard.Pushed(root, there, tip)
		if !ok {
			return M{"refused": []string{fmt.Sprintf(unreadText, remote)}}
		}
		for file, names := range found {
			if wanted[file] == nil {
				wanted[file] = map[string]bool{}
			}
			for _, n := range names {
				wanted[file][n] = true
			}
		}
	}
	var sessions []*Session
	g.d.state.mu.Lock()
	var candidates []*Session
	for _, s := range g.d.state.sessions {
		if s.Harness != "" && s.Cwd != "" {
			candidates = append(candidates, s)
		}
	}
	cwds := map[*Session]string{}
	for _, s := range candidates {
		cwds[s] = s.Cwd
	}
	g.d.state.mu.Unlock()
	for _, s := range candidates {
		if guard.Realpath(g.root(cwds[s])) == root {
			sessions = append(sessions, s)
		}
	}
	if len(wanted) == 0 || len(sessions) == 0 {
		return M{}
	}
	var files []string
	for f := range wanted {
		files = append(files, f)
	}
	sort.Strings(files)
	var edits []M
	for _, f := range files {
		var names []string
		for n := range wanted[f] {
			names = append(names, n)
		}
		sort.Strings(names)
		if len(names) > 0 {
			edits = append(edits, M{"file": f, "regions": names})
		}
	}
	refused := g.refusals(sessions, edits)
	platform.Log("main.push_checked", "root", root, "files", len(edits), "refused", len(refused))
	return M{"refused": refused}
}

func sha(s string) string {
	if strings.Trim(s, "0") == "" {
		return ""
	}
	return s
}

func (g *Guard) refusals(sessions []*Session, edits []M) []string {
	var others map[string]M
	var otherOrder []string
	var moved []M
	for _, s := range sessions {
		claims := []any{}
		for _, t := range g.d.work.Held(s) {
			claims = append(claims, M{"task": t.task, "claim": g.d.work.copyOf(t.held).Claim})
		}
		former := g.d.work.Former(s)
		for _, t := range g.d.work.Paused(s) {
			former = append(former, t.task)
		}
		var blocked []M
		unreachable := false
		for _, part := range parts(edits) {
			status, body, err := g.call(s, "/v1/intents/check", M{"edits": part, "tasks": claims, "former": former}, pushCheck)
			if err == nil && status >= 500 {
				err = fmt.Errorf("%w: intent check answered %d", errHubUnreachable, status)
			}
			if err != nil {
				platform.Log("intent.push_unchecked", "agent", s.Agent, "error", err.Error())
				unreachable = true
				break
			}
			if status != 200 {
				return []string{fmt.Sprintf(uncheckText, messageOr(body, status))}
			}
			for _, b := range list(body["blocked"]) {
				blocked = append(blocked, obj(b))
			}
		}
		if unreachable {
			continue
		}
		mine := map[string]M{}
		var order []string
		for _, b := range blocked {
			if str(b["moved"]) != "" {
				moved = append(moved, b)
				continue
			}
			key := str(b["file"]) + "\x00" + str(b["region"]) + "\x00" + str(obj(b["holder"])["task"])
			if _, ok := mine[key]; !ok {
				order = append(order, key)
			}
			mine[key] = b
		}
		if others == nil {
			others, otherOrder = mine, order
			continue
		}
		var kept []string
		for _, key := range otherOrder {
			if _, ok := mine[key]; ok {
				kept = append(kept, key)
			} else {
				delete(others, key)
			}
		}
		otherOrder = kept
	}
	lines := []string{}
	seen := map[string]bool{}
	add := func(line string) {
		if !seen[line] {
			seen[line] = true
			lines = append(lines, line)
		}
	}
	for _, b := range moved {
		add(fmt.Sprintf(pushMoved, str(b["moved"]), regions.Label(str(b["file"]), str(b["region"]))))
	}
	for _, key := range otherOrder {
		add(heldLine(pushHeld, others[key]))
	}
	return lines
}

// nextAct decides a party session's next act in a decision, or nil for none. With none set, through
// SetNegotiator, the daemon answers no decision at all.
type nextAct func(decision M, context M) (M, error)

// Negotiator answers decisions as the party sessions, one event at a time.
type Negotiator struct {
	d      *Daemon
	next   nextAct
	events chan M
}

func newNegotiator(d *Daemon) *Negotiator {
	return &Negotiator{d: d, events: make(chan M, 256)}
}

func (n *Negotiator) consider(event M) {
	kind := str(event["type"])
	if n.next != nil && (kind == "decision.opened" || kind == "decision.act") {
		select {
		case n.events <- event:
		default:
			platform.Log("daemon.negotiator", "error", "the queue is full", "event", event["id"])
		}
	}
}

func (n *Negotiator) run() {
	for {
		select {
		case <-n.d.hub.Stop:
			return
		case event := <-n.events:
			for _, s := range n.parties(event) {
				n.act(s, event)
			}
		}
	}
}

func (n *Negotiator) parties(event M) []*Session {
	decision := obj(event["data"])
	phase, _, _ := strings.Cut(str(decision["phase"]), ".")
	if !openPhases[phase] {
		return nil
	}
	thread := cmp.Or(str(decision["thread"]), str(event["thread"]))
	parties := map[string]bool{}
	for _, a := range list(decision["standing"]) {
		parties[str(a)] = true
	}
	n.d.state.mu.Lock()
	for a, role := range n.d.state.threads[thread] {
		if role == "party" {
			parties[a] = true
		}
	}
	n.d.state.mu.Unlock()
	ownTurn := event["type"] == "decision.act"
	var out []*Session
	for _, s := range n.d.state.Live("") {
		if parties[s.Agent] && (ownTurn || s.Agent != str(event["actor"])) {
			out = append(out, s)
		}
	}
	return out
}

func (n *Negotiator) show(s *Session, thread string) M {
	if thread == "" {
		return nil
	}
	status, body, err := n.d.hub.CallAs(s, "/v1/threads/show", M{"thread": thread}, 0)
	if err != nil || status != 200 || obj(body) == nil {
		platform.Log("daemon.negotiator", "thread", thread, "status", status)
		return nil
	}
	return obj(body)
}

func (n *Negotiator) act(s *Session, event M) {
	defer func() {
		if p := recover(); p != nil {
			platform.Log("daemon.negotiator", "error", fmt.Sprint(p))
		}
	}()
	decision := obj(event["data"])
	n.d.state.mu.Lock()
	context := M{"agent": s.Agent, "owner": s.Owner, "space": s.Space, "cwd": s.Cwd, "transcript_path": s.Transcript,
		"event": event}
	n.d.state.mu.Unlock()
	if shown := n.show(s, cmp.Or(str(decision["thread"]), str(event["thread"]))); shown != nil {
		context["thread"] = shown
	}
	envelope, err := n.next(decision, context)
	if err != nil {
		platform.Log("daemon.negotiator", "error", err.Error())
		return
	}
	if envelope == nil {
		return
	}
	out := M{}
	for k, v := range envelope {
		out[k] = v
	}
	if str(out["id"]) == "" {
		out["id"] = platform.NewID("")
	}
	out["from"], out["text"] = s.Agent, redactText(str(out["text"]))
	if data, ok := out["data"]; ok {
		out["data"] = redact(data)
	}
	if err := contract.CheckValue("envelope@1", out); err != nil {
		platform.Log("daemon.negotiator", "error", err.Error())
		return
	}
	status, body, err := n.d.hub.Answer(s, "/v1/decide", out, 0)
	if errors.Is(err, errHubUnreachable) {
		n.d.hub.Later(s, "/v1/decide", out, true)
		return
	}
	if status >= 300 {
		platform.Log("daemon.negotiator", "status", status, "error", errorCode(body))
	}
}
