// Package spec embeds the protocol: state machines, wire schemas and their fixtures.
package spec

import "embed"

//go:embed charts/*.json schemas/*.json fixtures/*.json
var FS embed.FS
