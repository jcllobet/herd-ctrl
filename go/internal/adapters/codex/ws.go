package codex

import (
	"bufio"
	"crypto/rand"
	"crypto/sha1"
	"encoding/base64"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
)

// The Codex app-server's unix socket speaks WebSocket: one JSON-RPC message per text frame.

const wsGUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

const maxFrame = 16 << 20

type WS struct {
	conn   net.Conn
	r      *bufio.Reader
	masked bool
}

// acceptKey is the Sec-WebSocket-Accept answer to a client's key.
func acceptKey(key string) string {
	h := sha1.Sum([]byte(key + wsGUID))
	return base64.StdEncoding.EncodeToString(h[:])
}

func dialWS(path string) (*WS, error) {
	conn, err := net.Dial("unix", path)
	if err != nil {
		return nil, err
	}
	nonce := make([]byte, 16)
	rand.Read(nonce)
	key := base64.StdEncoding.EncodeToString(nonce)
	fmt.Fprintf(conn, "GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"+
		"Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n", key)
	r := bufio.NewReader(conn)
	resp, err := http.ReadResponse(r, nil)
	if err != nil {
		conn.Close()
		return nil, err
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusSwitchingProtocols || resp.Header.Get("Sec-WebSocket-Accept") != acceptKey(key) {
		conn.Close()
		return nil, fmt.Errorf("the app-server refused the WebSocket upgrade (%s)", resp.Status)
	}
	return &WS{conn: conn, r: r, masked: true}, nil
}

// AcceptWS answers a client's upgrade on conn, for an app-server side such as codextest's.
func AcceptWS(conn net.Conn) (*WS, error) {
	r := bufio.NewReader(conn)
	req, err := http.ReadRequest(r)
	if err != nil {
		return nil, err
	}
	if req.Header.Get("Upgrade") != "websocket" {
		return nil, errors.New("not a WebSocket upgrade")
	}
	fmt.Fprintf(conn, "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n",
		acceptKey(req.Header.Get("Sec-WebSocket-Key")))
	return &WS{conn: conn, r: r}, nil
}

func (w *WS) writeFrame(op byte, payload []byte) error {
	head := []byte{0x80 | op}
	mask := byte(0)
	if w.masked {
		mask = 0x80
	}
	switch n := len(payload); {
	case n < 126:
		head = append(head, mask|byte(n))
	case n <= 0xFFFF:
		head = append(head, mask|126, byte(n>>8), byte(n))
	default:
		head = binary.BigEndian.AppendUint64(append(head, mask|127), uint64(n))
	}
	body := payload
	if w.masked {
		key := make([]byte, 4)
		rand.Read(key)
		head = append(head, key...)
		body = make([]byte, len(payload))
		for i, b := range payload {
			body[i] = b ^ key[i%4]
		}
	}
	_, err := w.conn.Write(append(head, body...))
	return err
}

func (w *WS) Write(message []byte) error { return w.writeFrame(0x1, message) }

// Read returns the next text message, answering pings and joining fragments.
func (w *WS) Read() ([]byte, error) {
	var message []byte
	for {
		fin, op, payload, err := w.readFrame()
		if err != nil {
			return nil, err
		}
		switch op {
		case 0x8:
			w.writeFrame(0x8, nil)
			return nil, io.EOF
		case 0x9:
			if err := w.writeFrame(0xA, payload); err != nil {
				return nil, err
			}
			continue
		case 0xA:
			continue
		}
		message = append(message, payload...)
		if len(message) > maxFrame {
			return nil, errors.New("a message over 16 MiB")
		}
		if fin {
			return message, nil
		}
	}
}

func (w *WS) readFrame() (bool, byte, []byte, error) {
	var head [2]byte
	if _, err := io.ReadFull(w.r, head[:]); err != nil {
		return false, 0, nil, err
	}
	fin, op := head[0]&0x80 != 0, head[0]&0x0F
	n := uint64(head[1] & 0x7F)
	switch n {
	case 126:
		var ext [2]byte
		if _, err := io.ReadFull(w.r, ext[:]); err != nil {
			return false, 0, nil, err
		}
		n = uint64(binary.BigEndian.Uint16(ext[:]))
	case 127:
		var ext [8]byte
		if _, err := io.ReadFull(w.r, ext[:]); err != nil {
			return false, 0, nil, err
		}
		n = binary.BigEndian.Uint64(ext[:])
	}
	if n > maxFrame {
		return false, 0, nil, errors.New("a frame over 16 MiB")
	}
	var key [4]byte
	if head[1]&0x80 != 0 {
		if _, err := io.ReadFull(w.r, key[:]); err != nil {
			return false, 0, nil, err
		}
	}
	payload := make([]byte, n)
	if _, err := io.ReadFull(w.r, payload); err != nil {
		return false, 0, nil, err
	}
	if head[1]&0x80 != 0 {
		for i := range payload {
			payload[i] ^= key[i%4]
		}
	}
	return fin, op, payload, nil
}

func (w *WS) Close() error { return w.conn.Close() }
