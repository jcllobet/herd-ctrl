//go:build darwin

package daemon

import "syscall"

func stamps(st *syscall.Stat_t) (mtime, ctime int64) {
	return st.Mtimespec.Nano(), st.Ctimespec.Nano()
}
