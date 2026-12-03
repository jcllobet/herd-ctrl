//go:build linux

package daemon

import "syscall"

func stamps(st *syscall.Stat_t) (mtime, ctime int64) {
	return st.Mtim.Nano(), st.Ctim.Nano()
}
