package main

import (
	"bytes"
	"cmp"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

// networkCommand runs pastor invite, join, access and sharing: a member's calls to the hub that let a new person
// in or set the network's token sharing. invite takes the member's owner token; the others speak for the person as
// the member's frontend does, with its frontend token, since the hub has no sign-in of its own.
func networkCommand(command string, args []string) error {
	fs := flag.NewFlagSet(command, flag.ExitOnError)
	hubURL := fs.String("hub", os.Getenv("PASTOR_HUB_URL"), "hub URL (PASTOR_HUB_URL)")
	tokenFile := fs.String("token-file", "", "the tokens file pastor serve --bootstrap-owner-tokens wrote")
	as := fs.String("as", os.Getenv("PASTOR_OWNER"), "the member whose tokens to use (PASTOR_OWNER)")
	out := fs.String("out", "", "join: write the new member's tokens file here (default LOGIN.json)")
	var repos many
	fs.Var(&repos, "repo", "access: a repository the person may work in, such as github.com/acme/payments, or * for all; repeat for more")
	login := ""
	if len(args) > 0 && !strings.HasPrefix(args[0], "-") {
		login, args = args[0], args[1:]
	}
	fs.Parse(args)
	if login == "" && fs.NArg() > 0 {
		login = fs.Arg(0)
	}
	usage := map[string]string{
		"invite": "pastor invite LOGIN --hub URL --token-file tokens.json --as YOUR_NAME",
		"join":   "pastor join LOGIN --hub URL --token-file tokens.json --as YOUR_NAME [--out LOGIN.json]",
		"access":  "pastor access LOGIN --repo github.com/acme/payments --hub URL --token-file tokens.json --as YOUR_NAME",
		"sharing": "pastor sharing on|off --hub URL --token-file tokens.json --as YOUR_NAME",
	}[command]
	if login == "" || *hubURL == "" || *tokenFile == "" || *as == "" || command == "access" && len(repos) == 0 ||
		command == "sharing" && login != "on" && login != "off" {
		return platform.Errorf("invalid_input", "Run "+usage+".", "pastor %s needs a login, --hub, --token-file and --as", command)
	}
	kind := "frontend"
	if command == "invite" {
		kind = "owner"
	}
	token, err := tokenFrom(*tokenFile, *as, kind)
	if err != nil {
		return err
	}
	method, path, body := "POST", "/v1/network/"+command, map[string]any{"login": login}
	switch command {
	case "access":
		body["repos"] = []string(repos)
	case "sharing":
		method, path, body = "PUT", "/v1/network/settings", map[string]any{"token_sharing": login}
	}
	answer, err := hubCall(method, strings.TrimRight(*hubURL, "/"), path, body, token)
	if err != nil {
		return err
	}
	switch command {
	case "invite":
		fmt.Printf("invited %s; the invite lasts 7 days. Next: pastor join %s --hub %s --token-file %s --as %s\n",
			login, login, *hubURL, *tokenFile, *as)
	case "join":
		path := *out
		if path == "" {
			path = login + ".json"
		}
		tokens, _ := json.MarshalIndent(map[string]map[string]any{login: {"owner": answer["token"]}}, "", " ")
		if err := os.WriteFile(path, tokens, 0o600); err != nil {
			return err
		}
		fmt.Printf("%s joined. Their owner token is in %s (mode 0600): hand it to them privately, then they run\n"+
			"  pastor daemon --hub %s --owner %s --token-file %s\nGive them repositories with: pastor access %s --repo REPO ...\n",
			login, path, *hubURL, login, path, login)
	case "access":
		fmt.Printf("%s may now work in: %s\n", login, strings.Join(repos, ", "))
	case "sharing":
		if login == "on" {
			fmt.Println("Token sharing is on: a member's unfinished task may go to a teammate's agent, on the terms each set with pastor install --give.")
		} else {
			fmt.Println("Token sharing is off: unfinished tasks go only to their owner's own agents.")
		}
	}
	return nil
}

func tokenFrom(path, owner, kind string) (string, error) {
	var tokens map[string]map[string]string
	raw, err := os.ReadFile(path)
	if err == nil {
		err = json.Unmarshal(raw, &tokens)
	}
	if err != nil || tokens[owner][kind] == "" {
		return "", platform.Errorf("invalid_input", "Pass the tokens file pastor serve --bootstrap-owner-tokens wrote, with your name as --as.",
			"%s has no %s token for %s", path, kind, owner)
	}
	return tokens[owner][kind], nil
}

func hubCall(method, base, path string, body any, token string) (map[string]any, error) {
	raw, _ := json.Marshal(body)
	r, err := http.NewRequest(method, base+path, bytes.NewReader(raw))
	if err != nil {
		return nil, platform.Errorf("invalid_input", "Pass the URL pastor serve printed, such as http://127.0.0.1:8787.", "bad hub URL %q", base)
	}
	r.Header.Set("Content-Type", "application/json")
	r.Header.Set("Authorization", "Bearer "+token)
	resp, err := (&http.Client{Timeout: 15 * time.Second}).Do(r)
	if err != nil {
		return nil, platform.Errorf("hub_unreachable", "Check that pastor serve runs at "+base+" and that this laptop can reach it.",
			"the hub at %s does not answer", base)
	}
	defer resp.Body.Close()
	answer, _ := io.ReadAll(resp.Body)
	var out map[string]any
	json.Unmarshal(answer, &out)
	if resp.StatusCode >= 300 {
		message, _ := out["message"].(string)
		hint, _ := out["hint"].(string)
		code, _ := out["error"].(string)
		if message == "" {
			message = fmt.Sprintf("the hub answered %d", resp.StatusCode)
		}
		return nil, platform.Errorf(cmp.Or(code, "invalid_input"), hint, "%s", message)
	}
	return out, nil
}
