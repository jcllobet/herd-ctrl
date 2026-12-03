package hub

import (
	"encoding/json"
	"fmt"
	"net/http"
	"sync"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

var eventTypes = sync.OnceValue(func() map[string]bool {
	out := map[string]bool{}
	for _, t := range contract.Schemas()["event@1"]["properties"].(map[string]any)["type"].(map[string]any)["enum"].([]any) {
		out[t.(string)] = true
	}
	return out
})

// Visible says whether a caller's stream shows an event, by the audience of its type.
func (h *Hub) Visible(tx *store.Tx, c *access.Caller, e events.Event) (bool, error) {
	audience := h.hear[e.Type]
	people := !c.IsAgent()
	switch {
	case !eventTypes()[e.Type]:
		return false, nil
	case e.Space == access.Network:
		by, _ := e.DataMap()["by"].(string)
		return audience == Members || (audience == People && people && access.OwnerOf(by) == c.Owner), nil
	case audience == Members:
		return false, nil
	}
	if ok, err := access.CanRead(tx, c.Owner, e.Space); !ok || err != nil {
		return false, err
	}
	switch {
	case audience == People:
		return people, nil
	case audience == Talkers && c.Role != "frontend":
		data := e.DataMap()
		from, _ := data["from"].(string)
		sentMS, _ := data["sent_ms"].(float64)
		why, err := access.Refusal(tx, e.Space, []string{from, c.Agent}, int64(sentMS))
		return why == "", err
	}
	return true, nil
}

// events streams the log as SSE from Last-Event-ID, filtered per caller. A caller who loses access, or whose
// token is revoked, has its stream closed before the next batch.
func (h *Hub) events(ctx *Ctx, w http.ResponseWriter, r *http.Request) error {
	space := ctx.Repo
	if space == access.Network && ctx.Query["space"] == "" {
		space = ""
	}
	cursor := r.Header.Get("Last-Event-ID")
	if !platform.IsULID(cursor) {
		cursor = ""
	}
	token := bearer(r)
	w.Header().Set("Content-Type", "text/event-stream")
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Accel-Buffering", "no")
	w.WriteHeader(200)
	flusher, _ := w.(http.Flusher)
	ping := func() error {
		_, err := w.Write([]byte(": ping\n\n"))
		if flusher != nil {
			flusher.Flush()
		}
		return err
	}
	if err := ping(); err != nil {
		return nil
	}
	timer := time.NewTimer(h.PingS)
	defer timer.Stop()
	for {
		wait := h.DB.Changed.Wait() // take the signal before reading, so no commit is missed between them
		var shown []events.Event
		var batch []events.Event
		closed := false
		err := h.DB.Read(func(tx *store.Tx) error {
			now, err := access.Authenticate(tx, token)
			if err != nil {
				return err
			}
			why, err := access.Gate(tx, ctx.Caller, ctx.Repo)
			if err != nil {
				return err
			}
			if now == nil || *now != *ctx.Caller || why != "" {
				closed = true
				return nil
			}
			if batch, err = events.After(tx, space, cursor); err != nil {
				return err
			}
			for _, e := range batch {
				ok, err := h.Visible(tx, ctx.Caller, e)
				if err != nil {
					return err
				}
				if ok {
					shown = append(shown, e)
				}
			}
			return nil
		})
		if err != nil || closed {
			return nil
		}
		for _, e := range shown {
			b, _ := json.Marshal(e)
			if _, err := fmt.Fprintf(w, "id: %s\ndata: %s\n\n", e.ID, b); err != nil {
				return nil
			}
		}
		if len(shown) > 0 && flusher != nil {
			flusher.Flush()
		}
		if len(batch) > 0 {
			cursor = batch[len(batch)-1].ID
			if len(batch) == events.Batch {
				continue
			}
			if len(shown) > 0 {
				timer.Reset(h.PingS)
			}
		}
		select {
		case <-r.Context().Done():
			return nil
		case <-h.stop:
			return nil
		case <-wait:
		case <-timer.C:
			if ping() != nil {
				return nil
			}
			timer.Reset(h.PingS)
		}
	}
}
