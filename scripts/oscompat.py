"""
Role: 운영체제마다 다른 것(파일 잠금, 글자 인코딩, 경로 구분자, 프로세스 띄우기)을 한 곳에서 맞춘다
Key Features: UTF-8 입출력, 잠금(fcntl 또는 msvcrt), `/` 로 통일한 상대 경로, 바꿔치기 재시도, 세션에서 떼어 띄우기, claude 실행 파일
Dependencies: 표준 라이브러리만
Notes:
  - 맥·리눅스의 동작은 예전 코드와 같아야 한다. Windows 에서만 다른 길로 간다.
  - 훅이 부르므로 python 3.9 에서 돌아야 한다.
  - msvcrt 의 잠금은 잠근 자리를 남이 읽지도 못하게 막는다. 그래서 내용이 없는 먼 자리(LOCK_AT)를 잠근다.
"""
import errno
import os
import shutil
import subprocess
import sys
import time

WINDOWS = os.name == "nt"
LOCK_AT = 1 << 30
BINARY = getattr(os, "O_BINARY", 0)     # 없으면 Windows 의 os.read·os.write 가 줄바꿈을 바꿔 길이가 어긋난다


def utf8_streams():
    """표준 입출력을 UTF-8 로 맞춘다. 한국어 Windows 의 기본값은 cp949 라 Claude Code 가 훅의 답을 읽지 못한다."""
    for s in (sys.stdin, sys.stdout, sys.stderr):
        try:
            if WINDOWS or s.encoding.lower().replace("-", "") != "utf8":
                s.reconfigure(encoding="utf-8", **({} if s is sys.stdin else {"newline": "\n"}))
        except (AttributeError, ValueError, OSError):
            pass                        # 시험이 바꿔 끼운 것이거나 닫혀 있다


def _msvcrt(fd, mode):
    import msvcrt
    at = os.lseek(fd, 0, os.SEEK_CUR)
    os.lseek(fd, LOCK_AT, os.SEEK_SET)
    try:
        msvcrt.locking(fd, getattr(msvcrt, mode), 1)
    finally:
        os.lseek(fd, at, os.SEEK_SET)


def try_lock(fd):
    """기다리지 않고 잠근다. 남이 잡고 있으면 False. 잠금을 지원하지 않는 디스크면 OSError."""
    try:
        if WINDOWS:
            _msvcrt(fd, "LK_NBLCK")
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as e:
        if isinstance(e, BlockingIOError) or (WINDOWS and e.errno in (errno.EACCES, errno.EDEADLK)):
            return False
        raise


def unlock_close(fd):
    """잠금을 풀고 닫는다. 잡지 못한 채 불러도 된다. Windows 는 닫기만 하면 언제 풀리는지 보장하지 않는다."""
    try:
        if WINDOWS:
            _msvcrt(fd, "LK_UNLCK")
    except OSError:
        pass
    finally:
        os.close(fd)


def open_folder_lock(folder):
    """폴더를 잠글 때 쓸 fd. Windows 는 폴더를 열 수 없어 그 안에 파일을 둔다. 이름은 위키의 .gitignore 가 이미 거르는 꼴이다."""
    if WINDOWS:
        return os.open(os.path.join(folder, ".lock.tmp"), os.O_RDWR | os.O_CREAT | BINARY, 0o644)
    return os.open(folder, os.O_RDONLY)


def replace(src, dst):
    """os.replace. Windows 는 남이 dst 를 읽는 동안 거절하므로 잠깐 다시 해 본다."""
    for left in range(10 if WINDOWS else 0, -1, -1):
        try:
            return os.replace(src, dst)
        except PermissionError:
            if not left:
                raise
            time.sleep(0.03)


def slash(path):
    """`/` 로 통일한 경로. 색인·커밋·안내문은 이 꼴만 쓴다. Git Bash 도 이 꼴을 읽는다."""
    return path.replace(os.sep, "/") if os.sep != "/" else path


def rel(path, root):
    return slash(os.path.relpath(path, root))


def user_id():
    return os.getuid() if hasattr(os, "getuid") else os.environ.get("USERNAME", "user")


def detached():
    """세션이 끝나도 남는 자식을 띄우는 Popen 인자."""
    if WINDOWS:
        return {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def claude():
    """claude 실행 파일. Windows 의 subprocess 는 PATHEXT 를 보지 않아 claude.cmd 를 이름만으로 찾지 못한다."""
    return (shutil.which("claude") if WINDOWS else None) or "claude"
