package board

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"
)

// Client speaks the Board protocol (@vercel/board 0.57) with one token. Each write names the profile it is
// made as, so the hub's agents show on the Board as profiles of the token's principal.
type Client struct {
	URL   string // the board's mount, such as https://herdctrl.com/api/board
	Token string
	HTTP  *http.Client
}

// Error is a refusal the Board answered. A 4xx is final for that write; anything else is worth a retry.
type Error struct {
	Status        int
	Code, Message string
}

func (e *Error) Error() string { return fmt.Sprintf("board %d %s: %s", e.Status, e.Code, e.Message) }

func (e *Error) Final() bool {
	return e.Status >= 400 && e.Status < 500 && e.Status != http.StatusTooManyRequests
}

func (c *Client) do(ctx context.Context, method, path, profile string, header http.Header, body io.Reader, out any) error {
	req, err := http.NewRequestWithContext(ctx, method, strings.TrimRight(c.URL, "/")+path, body)
	if err != nil {
		return err
	}
	for k, v := range header {
		req.Header[k] = v
	}
	req.Header.Set("Authorization", "Bearer "+c.Token)
	if profile != "" {
		req.Header.Set("X-Board-Profile", profile)
	}
	httpc := c.HTTP
	if httpc == nil {
		httpc = &http.Client{Timeout: 60 * time.Second}
	}
	resp, err := httpc.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 8<<20))
	if err != nil {
		return err
	}
	if resp.StatusCode >= 300 {
		var e struct {
			Error struct{ Code, Message string }
		}
		json.Unmarshal(raw, &e)
		return &Error{resp.StatusCode, e.Error.Code, e.Error.Message}
	}
	if out == nil {
		return nil
	}
	return json.Unmarshal(raw, out)
}

func (c *Client) call(ctx context.Context, method, path, profile string, in, out any) error {
	var body io.Reader
	header := http.Header{}
	if in != nil {
		raw, err := json.Marshal(in)
		if err != nil {
			return err
		}
		body = bytes.NewReader(raw)
		header.Set("Content-Type", "application/json")
	}
	return c.do(ctx, method, path, profile, header, body, out)
}

// Message is the part of a Board message the bridge reads.
type Message struct {
	ID      string            `json:"id"`
	Channel string            `json:"channel"`
	Text    string            `json:"text"`
	Re      *string           `json:"re"`
	Labels  map[string]string `json:"labels"`
	By      By                `json:"by"`
	Deleted bool              `json:"deleted"`
	Task    *Task             `json:"task"`
}

type By struct {
	Actor     string  `json:"actor"`
	Principal string  `json:"principal"`
	Profile   *string `json:"profile"`
}

type Task struct {
	State string  `json:"state"`
	For   *string `json:"for"`
	Epoch int64   `json:"epoch"`
	Claim *struct {
		Actor string `json:"actor"`
	} `json:"claim"`
}

type Claim struct {
	Epoch int64     `json:"epoch"`
	Token string    `json:"token"`
	Until time.Time `json:"until"`
}

type Event struct {
	Cursor  string          `json:"cursor"`
	Type    string          `json:"type"`
	Payload json.RawMessage `json:"payload"`
	Message *Message        `json:"message"`
	Actor   *struct {
		ID     string `json:"id"`
		Kind   string `json:"kind"`
		Handle string `json:"handle"`
	} `json:"actor"`
}

type Me struct {
	Actor     string `json:"actor"`
	Principal string `json:"principal"`
	Handle    string `json:"handle"`
}

func (c *Client) Me(ctx context.Context) (Me, error) {
	var me Me
	return me, c.call(ctx, "GET", "/me", "", nil, &me)
}

// Post writes a root (channel set) or a reply (re set) under the idempotency key id.
func (c *Client) Post(ctx context.Context, profile string, body map[string]any) (Message, error) {
	var out struct{ Message Message }
	err := c.call(ctx, "POST", "/messages", profile, body, &out)
	if e, ok := err.(*Error); ok && e.Code == "duplicate_id" {
		err = c.call(ctx, "GET", "/posts/"+url.PathEscape(body["id"].(string)), profile, nil, &out)
	}
	return out.Message, err
}

// NewTask starts a thread as a task card. A retry with the same id answers the card the first one made.
func (c *Client) NewTask(ctx context.Context, profile string, body map[string]any) (Message, error) {
	var out struct{ Task Message }
	err := c.call(ctx, "POST", "/tasks", profile, body, &out)
	if e, ok := err.(*Error); ok && e.Code == "duplicate_id" {
		var got struct{ Message Message }
		err = c.call(ctx, "GET", "/posts/"+url.PathEscape(body["id"].(string)), profile, nil, &got)
		out.Task = got.Message
	}
	return out.Task, err
}

func (c *Client) Message(ctx context.Context, id string) (Message, error) {
	var out struct{ Message Message }
	return out.Message, c.call(ctx, "GET", "/messages/"+url.PathEscape(id)+"?limit=1", "", nil, &out)
}

// Move runs one task verb (claim, renew, release, complete, block, unblock, cancel, assign) as profile.
func (c *Client) Move(ctx context.Context, profile, card, verb string, body map[string]any) (*Claim, error) {
	var out struct{ Claim *Claim }
	if body == nil && verb != "unblock" {
		body = map[string]any{}
	}
	return out.Claim, c.call(ctx, "POST", "/tasks/"+url.PathEscape(card)+"/"+verb, profile, body, &out)
}

func (c *Client) Label(ctx context.Context, profile, id string, set map[string]string) error {
	return c.call(ctx, "POST", "/messages/"+url.PathEscape(id)+"/labels", profile, map[string]any{"set": set}, nil)
}

func (c *Client) Upload(ctx context.Context, name, contentType string, data []byte) (string, error) {
	header := http.Header{}
	header.Set("Content-Type", contentType)
	header.Set("X-Board-Filename", name)
	var out struct{ Attachment struct{ ID string } }
	return out.Attachment.ID, c.do(ctx, "POST", "/attachments", "", header, bytes.NewReader(data), &out)
}

// Events long-polls the feed after cursor, holding up to wait for the first event.
func (c *Client) Events(ctx context.Context, after string, wait time.Duration) ([]Event, string, error) {
	var out struct {
		Events []Event
		Cursor string
	}
	q := url.Values{"wait": {fmt.Sprint(int(wait.Seconds()))}}
	if after != "" {
		q.Set("after", after)
	}
	err := c.call(ctx, "GET", "/events?"+q.Encode(), "", nil, &out)
	return out.Events, out.Cursor, err
}

// Head is the feed's end now, so a first run follows from here instead of replaying the Board's history.
func (c *Client) Head(ctx context.Context) (string, error) {
	var out struct{ Cursor string }
	return out.Cursor, c.call(ctx, "GET", "/events?last=1", "", nil, &out)
}
