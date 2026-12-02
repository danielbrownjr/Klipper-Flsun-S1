"""Persist a text file by same-directory replacement."""

import os
import shutil
import stat
import tempfile


class DurabilityUncertain(OSError):
    """The replacement is visible, but directory sync did not succeed."""


def open_regular(filename, mode="r", *, dir_fd=None):
    """Return a stream owning a verified regular-file descriptor."""
    fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                 dir_fd=dir_fd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("Persistence source must be a regular file")
        return os.fdopen(fd, mode)
    except BaseException:
        os.close(fd)
        raise


def _preserve_permissions(stream, info):
    current = os.fstat(stream.fileno())
    if (info.st_uid, info.st_gid) != (current.st_uid, current.st_gid):
        try:
            os.fchown(stream.fileno(), info.st_uid, info.st_gid)
        except PermissionError as exc:
            raise PermissionError("Cannot preserve persistence file ownership") from exc
    os.fchmod(stream.fileno(), stat.S_IMODE(info.st_mode) & 0o777)


def replace_text(filename, write, backup=None):
    """Write under a single-writer contract in a trusted directory.

    Reject symlink/nonregular targets. A requested backup must be a new
    sibling; it remains available if replacement fails.
    """
    parent, name = os.path.split(os.path.abspath(filename))
    if backup is not None:
        backup_parent, backup = os.path.split(os.path.abspath(backup))
        if backup_parent != parent or backup == name:
            raise ValueError("Backup must be a distinct sibling")
    dir_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    temporary = None
    try:
        try:
            info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            if backup is not None:
                raise
            info = None
        if info is not None and not stat.S_ISREG(info.st_mode):
            raise OSError("Persistence target must be a regular file")
        with tempfile.NamedTemporaryFile(mode="w", dir=parent, delete=False) as stream:
            temporary = os.path.basename(stream.name)
            if info is not None:
                _preserve_permissions(stream, info)
            write(stream)
            stream.flush()
            os.fsync(stream.fileno())
        if backup is not None:
            # Backup bytes have a distinct inode even if install fails.
            with open_regular(name, "rb", dir_fd=dir_fd) as source:
                with tempfile.NamedTemporaryFile(dir=parent) as copy:
                    _preserve_permissions(copy, info)
                    shutil.copyfileobj(source, copy)
                    copy.flush()
                    os.fsync(copy.fileno())
                    os.link(os.path.basename(copy.name), backup,
                            src_dir_fd=dir_fd, dst_dir_fd=dir_fd,
                            follow_symlinks=False)
            os.fsync(dir_fd)
        os.replace(temporary, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        temporary = None
        try:
            os.fsync(dir_fd)
        except OSError as exc:
            raise DurabilityUncertain("Replacement visible; directory sync failed") from exc
    finally:
        try:
            if temporary is not None:
                os.unlink(temporary, dir_fd=dir_fd)
        finally:
            os.close(dir_fd)
