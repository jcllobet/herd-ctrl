package daemon

import (
	"reflect"
	"sort"
	"testing"
)

// What an agent reads from pastor_task: the title it gave the task, and nothing of Pastor's own bookkeeping.
func TestTheTaskToolTakesATitleAndShowsOnlyWhatAnAgentActsOn(t *testing.T) {
	t.Parallel()
	h := newHeld(t)
	h.hookAs("s-a", "session_start", "/hook/session", nil)
	status, made := h.l.local("pastor_task", M{"action": "create", "title": "Retry failed refunds",
		"text": "Refunds that fail with a 5xx are retried three times."}, caller("s-a"))
	if status != 200 {
		t.Fatalf("create %d %v", status, made)
	}
	id := str(made["id"])
	if kept := h.task(id); kept["title"] != "Retry failed refunds" || kept["text"] != "Refunds that fail with a 5xx are retried three times." {
		t.Fatalf("the hub kept %v", kept)
	}
	status, held := h.l.local("pastor_task", M{"action": "claim", "task": id}, caller("s-a"))
	if status != 200 {
		t.Fatalf("claim %d %v", status, held)
	}
	shown := M{"create": made, "claim": held, "show": nil, "status": nil}
	_, shown["show"] = h.l.local("pastor_task", M{"action": "show", "task": id}, caller("s-a"))
	_, shown["status"] = h.l.local("pastor_status", M{}, caller("s-a"))
	for call, body := range shown {
		for _, internal := range []string{"claim", "claim_hash", "epoch", "lease_until_ms", "slice_ends_ms", "record_seq",
			"snapshot_commit", "snapshot_ref", "snapshot_taken_ms"} {
			if found(body, internal) {
				t.Errorf("%s shows %s: %v", call, internal, body)
			}
		}
	}
	task := obj(shown["claim"].(M)["task"])
	if task["id"] != id || task["title"] != "Retry failed refunds" || task["state"] != "working" {
		t.Fatalf("claim shows %v", task)
	}
	var keys []string
	for key := range obj(shown["status"]) {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	want := []string{"agent", "decisions", "hub", "owner", "presence", "space", "tasks", "threads", "unread"}
	if !reflect.DeepEqual(keys, want) {
		t.Fatalf("pastor_status shows %v, want %v", keys, want)
	}
}

// found says whether key is anywhere in a tool's answer.
func found(body any, key string) bool {
	switch v := body.(type) {
	case M:
		if _, ok := v[key]; ok {
			return true
		}
		for _, inner := range v {
			if found(inner, key) {
				return true
			}
		}
	case []any:
		for _, inner := range v {
			if found(inner, key) {
				return true
			}
		}
	}
	return false
}

func TestTheStatusToolNamesEachTaskAndWhetherItIsPaused(t *testing.T) {
	t.Parallel()
	h := newHeld(t)
	first := h.hold("s-a", 0)
	if status, answer := h.l.local("pastor_task", M{"action": "pause", "task": first}, caller("s-a")); status != 200 {
		t.Fatalf("pause %d %v", status, answer)
	}
	second := h.hold("s-a", 0)
	_, shown := h.l.local("pastor_status", M{}, caller("s-a"))
	var tasks [][]string
	for _, item := range list(shown["tasks"]) {
		tasks = append(tasks, []string{str(obj(item)["task"]), str(obj(item)["state"])})
	}
	sort.Slice(tasks, func(i, j int) bool { return tasks[i][1] < tasks[j][1] })
	want := [][]string{{first, "paused"}, {second, "working"}}
	if !reflect.DeepEqual(tasks, want) {
		t.Fatalf("status shows %v, want %v", tasks, want)
	}
}
