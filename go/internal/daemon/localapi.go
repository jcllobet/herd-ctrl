package daemon

import (
	"cmp"
	"errors"
	"fmt"
	"net/url"
	"sort"
	"strings"

	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

var offline = M{"error": "hub_unreachable", "message": "the Pastor hub cannot be reached right now",
	"hint": "Check the network and the hub URL the daemon was started with, then try again."}

type tool func(d *Daemon, s *Session, args M) (int, any, error)

var tools = map[string]tool{"pastor_send": sendTool, "pastor_inbox": inboxTool, "pastor_discuss": discussTool,
	"pastor_task": taskTool, "pastor_decide": decideTool, "pastor_status": statusTool, "pastor_ask": askTool}

func statusOf(err error) (int, any) {
	if errors.Is(err, errHubUnreachable) {
		return 503, offline
	}
	var refused *Refused
	if errors.As(err, &refused) {
		return refused.Status, refused.Payload
	}
	var pe *platform.Error
	if errors.As(err, &pe) {
		// daemon_busy is the daemon's own overload, not the caller's mistake, so it keeps its 503.
		if pe.Code == "daemon_busy" {
			return 503, errorBody(pe)
		}
		status := platform.Status[pe.Code]
		if status == 0 || status >= 500 {
			status = 400
		}
		return status, errorBody(pe)
	}
	return 500, refusal("internal_error", "the daemon failed on this call", "The daemon log has the details.")
}

// handleLocal runs one local MCP tool for the session its caller names, with arguments checked against the
// tool's schema.
func handleLocal(d *Daemon, name string, in M) (int, any) {
	t := tools[name]
	if t == nil {
		var names []string
		for n := range tools {
			names = append(names, n)
		}
		sort.Strings(names)
		return 404, refusal("not_found", "no Pastor tool "+name, "Tools: "+strings.Join(names, ", ")+".")
	}
	args := obj(in["arguments"])
	if args == nil {
		args = M{}
	}
	decoded, err := contract.Decoded("tool."+name+"@1", args)
	if err != nil {
		return statusOf(err)
	}
	s, err := d.Caller(obj(in["caller"]))
	if err != nil {
		return statusOf(err)
	}
	status, answer, err := t(d, s, decoded.(map[string]any))
	if err != nil {
		return statusOf(err)
	}
	return status, answer
}

func (d *Daemon) hubAs(s *Session, path string, body any) (int, any, error) {
	return d.hub.CallAs(s, path, body, 0)
}

func sendTool(d *Daemon, s *Session, args M) (int, any, error) {
	d.hub.place(s)
	d.state.mu.Lock()
	space := s.Space
	d.state.mu.Unlock()
	act := str(args["act"])
	if act == "" {
		act = "say"
		if str(args["in_reply_to"]) != "" {
			act = "answer"
		}
	}
	urgency := cmp.Or(str(args["urgency"]), "interrupt")
	envelope := M{"id": platform.NewID(""), "space": space, "from": s.Agent, "to": parseRecipients(args["to"]), "act": act,
		"text": redactText(str(args["text"])), "urgency": urgency}
	for _, name := range []string{"thread", "in_reply_to"} {
		if v := str(args[name]); v != "" {
			envelope[name] = v
		}
	}
	if secs, ok := num(args["reply_by_s"]); ok {
		envelope["reply_by_ms"] = platform.NowMS() + secs*1000
	}
	if err := checkEnvelope(envelope); err != nil {
		return 0, nil, err
	}
	if reply := str(args["in_reply_to"]); reply != "" {
		for _, e := range d.state.markRead(s, []string{reply}) {
			d.hub.Later(s, "/v1/receipts", receiptUpdate(e.ID(), read, ""), false)
		}
	}
	status, body, err := d.hubAs(s, "/v1/send", envelope)
	queued := errors.Is(err, errHubUnreachable) || err == nil && hubTrouble(status)
	platform.Log("daemon.sent", "agent", s.Agent, "message", envelope["id"], "status", status, "queued", queued)
	if queued {
		d.hub.Later(s, "/v1/send", envelope, true)
		return 200, M{"queued": true, "id": envelope["id"],
			"note": "the hub is unreachable; the daemon will send this with the same id when it is back"}, nil
	}
	return status, body, err
}

func checkEnvelope(envelope M) error { return contract.CheckValue("envelope@1", envelope) }

func inboxTool(d *Daemon, s *Session, args M) (int, any, error) {
	body := M{}
	if t := str(args["thread"]); t != "" {
		body["thread"] = t
	}
	status, answer, err := d.hubAs(s, "/v1/inbox", body)
	if err != nil || status != 200 {
		return status, answer, err
	}
	var messages []string
	items := list(obj(answer)["messages"])
	if items == nil {
		items = list(answer)
	}
	for _, item := range items {
		if id := str(obj(item)["id"]); id != "" {
			messages = append(messages, id)
		}
	}
	d.state.markRead(s, messages)
	for _, id := range messages {
		d.hub.Later(s, "/v1/receipts", receiptUpdate(id, read, ""), false)
	}
	return status, answer, nil
}

func listed(v any) []any {
	if s, ok := v.(string); ok {
		return []any{s}
	}
	return list(v)
}

func discussTool(d *Daemon, s *Session, args M) (int, any, error) {
	body := M{"app": "discuss", "topic": args["topic"], "with": listed(args["with"])}
	if mode := str(args["mode"]); mode != "" {
		body["mode"] = mode
	}
	return d.hubAs(s, "/v1/threads/open", body)
}

// shareable is a record an agent passes itself: refused when its diff holds a secret, redacted otherwise.
func shareable(record any) (any, error) {
	if diff, ok := obj(record)["diff"].(string); ok && redactText(diff) != diff {
		return nil, platform.Errorf("invalid_input",
			"Leave that file's hunks out of the diff, list it in withheld with why \"secret\", and check in again. A successor never applies a withheld file.",
			"$.record.diff: holds a secret-shaped value, which never leaves the laptop")
	}
	return redact(record), nil
}

// answered is a tool's answer about a task, with only the fields an agent acts on; a refusal passes whole.
func answered(status int, body any) any {
	m := obj(body)
	if status != 200 || m == nil {
		return body
	}
	if task := obj(m["task"]); task != nil {
		out := M{"task": contract.AgentTask(task)}
		if record, ok := m["record"]; ok {
			out["record"] = record
		}
		return out
	}
	return contract.AgentTask(m)
}

func taskTool(d *Daemon, s *Session, args M) (int, any, error) {
	action, name := str(args["action"]), str(args["task"])
	if action == "create" {
		body := M{"text": str(args["text"])}
		if title := str(args["title"]); title != "" {
			body["title"] = title
		}
		if name != "" {
			body["id"] = name
		}
		status, made, err := d.hubAs(s, "/v1/tasks", body)
		return status, answered(status, made), err
	}
	if name == "" {
		return 0, nil, platform.Errorf("invalid_input", "Pass task, the id from task.ready.", "$.task: %s names a task", action)
	}
	switch action {
	case "show":
		status, body, err := d.hubAs(s, "/v1/tasks/"+url.PathEscape(name), nil)
		return status, answered(status, body), err
	case "records":
		return d.hubAs(s, "/v1/tasks/"+url.PathEscape(name)+"/records", nil)
	case "claim", "resume":
		status, body, err := d.hubAs(s, "/v1/tasks/"+url.PathEscape(name)+"/"+action, M{})
		if err != nil {
			return 0, nil, err
		}
		if m := obj(body); status == 200 && str(m["claim"]) != "" {
			if err := d.work.Claimed(s, name, m); err != nil {
				return 0, nil, err
			}
		}
		return status, answered(status, body), nil
	}
	status, body, err := d.work.Write(s, name, action, args, shareable)
	return status, answered(status, body), err
}

func decideTool(d *Daemon, s *Session, args M) (int, any, error) {
	thread := str(args["thread"])
	envelope := M{"id": platform.NewID(""), "from": s.Agent, "to": []any{M{"kind": "thread", "id": thread}},
		"thread": thread, "act": args["act"], "text": redactText(str(args["text"]))}
	if proposal, ok := args["proposal"]; ok && proposal != nil {
		plan := redact(proposal)
		if err := contract.CheckValue("plan@1", plan); err != nil {
			return 0, nil, err
		}
		envelope["data"] = []any{M{"schema": "plan@1", "value": plan}}
	}
	if err := checkEnvelope(envelope); err != nil {
		return 0, nil, err
	}
	return d.hubAs(s, "/v1/decide", envelope)
}

// askNote tells the agent that an open question needs nothing more from it.
const askNote = "The answer arrives in this session by itself, as a Pastor message. Do not wait or sleep for it: carry on, and read it when it arrives."

func askTool(d *Daemon, s *Session, args M) (int, any, error) {
	body := M{}
	for k, v := range args {
		body[k] = v
	}
	body["question"] = redactText(str(args["question"]))
	status, answer, err := d.hubAs(s, "/v1/ask", body)
	if m := obj(answer); status == 200 && m != nil && m["answer"] == nil && m["reason"] == nil {
		m["note"] = askNote
	}
	return status, answer, err
}

func statusTool(d *Daemon, s *Session, _ M) (int, any, error) {
	return 200, d.SessionStatus(s), nil
}

// Suggestions lists, accepts or declines suggestions with the owner's own token, for pastor suggestions: a person
// decides them, never an agent.
func (d *Daemon) Suggestions(in M) (int, any) {
	action, id := str(in["action"]), str(in["id"])
	var path string
	var body any
	switch action {
	case "list":
		query := url.Values{}
		if repo := str(in["repo"]); repo != "" {
			query.Set("repo", repo)
		} else {
			query.Set("mine", "1")
		}
		path = "/v1/suggestions?" + query.Encode()
	case "accept":
		path, body = "/v1/suggestions/"+url.PathEscape(id)+"/accept", M{}
		if note := str(in["note"]); note != "" {
			body = M{"note": note}
		}
	case "decline":
		path, body = "/v1/suggestions/"+url.PathEscape(id)+"/decline", M{"reason": str(in["reason"])}
	default:
		return 400, refusal("invalid_input", fmt.Sprintf("no suggestions action %q", action), "Use list, accept or decline.")
	}
	status, answer, err := d.hub.AsOwner("", path, body)
	if err != nil {
		return 503, offline
	}
	return status, answer
}

// Sharing reads, or with take or give sets, the owner's terms for handing work over and taking it, with the
// owner's own token, for pastor install's sharing question.
func (d *Daemon) Sharing(in M) (int, any) {
	terms := M{}
	for _, k := range []string{"take", "give"} {
		if v := str(in[k]); v != "" {
			terms[k] = v
		}
	}
	method, body := "PUT", any(terms)
	if len(terms) == 0 {
		method, body = "GET", nil
	}
	status, answer, err := d.hub.AsOwner(method, "/v1/network/me/handoffs", body)
	if err != nil {
		return 503, offline
	}
	return status, answer
}

// Doctor checks the hub link for pastor doctor: whether the hub answers, whether it takes the owner's token,
// and the owner's membership and repository access, with the space a work tree's origin names.
func (d *Daemon) Doctor(root string) M {
	out := M{"owner": d.Owner, "hub": d.hub.URL, "hub_connected": d.hub.Connected()}
	if root != "" {
		out["space"] = d.hub.spaceAt(root)
	}
	status, answer, err := d.hub.AsOwner("", "/v1/network", nil)
	switch {
	case err != nil:
		out["hub_reachable"] = false
		out["error"] = err.Error()
		return out
	case status == 401 || status == 403:
		out["hub_reachable"], out["token_valid"] = true, false
		out["error"] = errorCode(answer)
		return out
	case status != 200:
		out["hub_reachable"], out["error"] = true, fmt.Sprintf("the hub answered %d", status)
		return out
	}
	out["hub_reachable"], out["token_valid"] = true, true
	for _, item := range list(answer) {
		m := obj(item)
		if str(m["login"]) == d.Owner {
			out["member"] = m["state"]
			out["repos"] = m["repos"]
		}
	}
	return out
}
