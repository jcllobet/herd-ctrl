package hub

import (
	"regexp"
	"strings"
)

var (
	scheme   = regexp.MustCompile(`(?i)^[a-z][a-z0-9+.-]*://`)
	userinfo = regexp.MustCompile(`^[^@/]+@`)
	hostPort = regexp.MustCompile(`^([^/:]+):\d+/`)
	scpColon = regexp.MustCompile(`^([^/:]+):`)
)

// NormalizeSpace turns any git remote into the space key: git@github.com:Acme/Pay.git -> github.com/acme/pay.
func NormalizeSpace(remote string) string {
	text := scheme.ReplaceAllString(strings.TrimSpace(remote), "")
	text = userinfo.ReplaceAllString(text, "")
	text = hostPort.ReplaceAllString(text, "$1/")
	text = scpColon.ReplaceAllString(text, "$1/")
	text = strings.TrimSuffix(strings.TrimRight(text, "/"), ".git")
	return strings.ToLower(strings.TrimRight(text, "/"))
}
