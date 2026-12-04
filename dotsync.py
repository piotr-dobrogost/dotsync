#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Keeps copies of your config files in a git repo (the data repo) and moves changes between it and ~ in both directions.
In the data repo, common/ (shared) and hosts/<hostname>/ (per machine) mirror the layout of ~: `push` saves ~ -> repo (commit + push),
`pull` runs git pull in the repo, then writes repo -> ~ (new machine / other host).

Usage: dotsync.py [-H host] [-r repo] [command] [options]      (no command: status)
  -H host   host other than `hostname -s`
  -r repo   data repo: default $DOTSYNC_REPO, else ~/dotfiles

  init                    create the data repo (git init, branch main) if missing, then ask for the URL of origin (empty answer: skip)
  status [--strict]       overview (default): what push would commit, in sections common, hosts and other, each starting with a summary (nothing is copied)
  push [-n] [--strict] [--no-commit] [--squash]
                          ~ -> repo: refresh the copies, then commit + push all changes in the repo;
                          -n only show, --no-commit skip commit/push, --squash flatten history before pushing (--force-with-lease)
  pull [-n] [--strict]    git pull --ff-only (a failure is reported, not fatal), then repo -> ~ (new machine / recovery); also links ~/.local/bin/dotsync to this script if missing
  rm FILE... [-n] [--with-local] [--no-commit]
                          stop tracking: remove the file from the repo (+ commit of just that removal + push); --with-local also removes it from ~
  unwanted PATH... [-n]   list a file, symlink or directory in ~ that should not exist (kept in <repo>/unwanted, shared by all hosts);
                          status warns while it exists
  watch [status] [--summary]
                          list files in ~ that match a watched pattern but are not in the data repo (common/ or hosts/<host>/);
                          --summary print only their number
  watch list              show the watched patterns
  watch add PATTERN       watch a glob pattern, quoted (*, ?, [..], ** for any depth; kept in <repo>/watch, shared by all hosts)
  remote [URL]            show or set the URL of the remote repo (origin) that push sends to
  systemd                 list files and symlinks in ~/.config/systemd/user/*wants (what `systemctl --user enable` created)
  add [FILE...] [--watched N] [-n] [--common]
                          start tracking new files (or symlinks, kept as symlinks) from ~ in hosts/<host>/ (--common: in common/, shared by all hosts;
                          with --common, a *.local name anywhere in the path (except a plain .local) triggers a warning and a question whether to add it for the host instead)
                          --watched N: all files matching watched pattern number N (see watch list) that are not in the repo yet

A .gitignore from ~ is stored in the repo as .gitignore.dotsync.
The file list is whatever already lies in common/ and hosts/<host>/ (a file in hosts/ overrides the same one in common/); add new files with add.
A file counts as changed when it differs in anything other than state lines (STATE; --strict disables that); it is then copied whole.
"""
import argparse, glob, os, re, shutil, socket, subprocess, sys, tempfile
from pathlib import Path

# "State" lines (window sizes, histories) that change just from using the programs.
# Used only for comparison — the whole file is copied. Patterns must match the whole line.
STATE = {
    "*": [r"(Dialog |Window )?Size\s*=.*", r"Geometry\s*=.*", r"(Width|Height) \d+\s*=.*",
          r".*-(geometry|state)\s*=.*"],
    "krusaderrc": [r".*(History|Completion)( list)?\s*=.*", r"PopularUrls\w*\s*=.*", r"Entrys\s*=.*", r"Url\s*=.*",
                   r"Window (Width|Height)\s*=.*", r"Start (Position|Size)\s*=.*", r"Splitter Sizes\s*=.*",
                   r"State\s*=.*", r"CurrentItems\s*=.*"],
    "plasma-org.kde.plasma.desktop-appletsrc": [r"screenMapping\s*=.*", r"ItemGeometries\w*\s*=.*"],
    "kdiff3rc": [r"Recent\w*Files\s*=.*"],
    "spectaclerc": [r"lastImageSave\w*Location\s*=.*"],
}
STATE_SECTIONS = {"*": [r"Recent ?Files"], "krusaderrc": [r"closedTab_.*"]}  # whole [name]... sections (including [name][x] subsections)

def content(path, strict):
    if strict:
        return path.read_text(errors="replace").splitlines()
    pats = [re.compile(x) for x in STATE["*"] + STATE.get(path.name, [])]
    secs = [re.compile(x) for x in STATE_SECTIONS["*"] + STATE_SECTIONS.get(path.name, [])]
    out, skip = [], False
    for l in path.read_text(errors="replace").splitlines():
        m = re.match(r"\[([^\]]+)\]", l)
        if m:
            skip = any(r.fullmatch(m.group(1)) for r in secs)
        if not skip and not any(r.fullmatch(l) for r in pats):
            out.append(l)
    return out

def same(a, b, strict):  # symlinks are equal when their targets are equal, regular files when their content is
    if a.is_symlink() or b.is_symlink():
        return a.is_symlink() and b.is_symlink() and os.readlink(a) == os.readlink(b)
    return content(a, strict) == content(b, strict)

def put(src, dst):  # copy a file or recreate a symlink (target verbatim)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink():  # copy2 onto a symlink would write through to its target
        dst.unlink()
    if src.is_symlink():
        dst.unlink(missing_ok=True)
        os.symlink(os.readlink(src), dst)
    else:
        shutil.copy2(src, dst)

GITIGNORE_STORED = ".gitignore.dotsync"  # name of a tracked .gitignore in the repo, so that git does not apply it to the data repo

def tag(path):  # suffix of an output line about a symlink
    return " (link)" if path.is_symlink() else ""

VERBS = ("init", "status", "push", "pull", "add", "rm", "unwanted", "systemd", "remote", "watch")
ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
ap.add_argument("-H", "--host", default=socket.gethostname().split(".")[0])
ap.add_argument("-r", "--repo", default=os.environ.get("DOTSYNC_REPO", "~/dotfiles"), help="data repo (default: $DOTSYNC_REPO, else ~/dotfiles)")
sub = ap.add_subparsers(dest="cmd")
def verb(name, help, strict=False, dry=False):
    p = sub.add_parser(name, help=help)
    if strict: p.add_argument("--strict", action="store_true", help="do not ignore state lines")
    if dry: p.add_argument("-n", "--dry-run", action="store_true", help="only show, change nothing")
    return p
verb("init", "create the data repo if missing and ask for the URL of origin")
verb("status", "overview of changes (default)", strict=True)
y = verb("push", "~ -> repo, commit + push", strict=True, dry=True)
y.add_argument("--squash", action="store_true", help="flatten history to a single commit before pushing (push --force-with-lease)")
y.add_argument("--no-commit", action="store_true", help="do not commit or push after refreshing the copies")
verb("pull", "repo -> ~", strict=True, dry=True)
p = verb("add", "start tracking files from ~ in hosts/<host>/ (--common: in common/)", dry=True)
p.add_argument("files", nargs="*", metavar="FILE")
p.add_argument("--watched", type=int, metavar="N", help="add the files matching watched pattern number N that are not in the repo yet")
p.add_argument("--common", action="store_true", help="into common/ (shared by all hosts)")
p = verb("rm", "remove files from the repo (they stay in ~ by default)", dry=True)
p.add_argument("files", nargs="+", metavar="FILE")
p.add_argument("--with-local", action="store_true", help="also remove the file from ~")
p.add_argument("--no-commit", action="store_true", help="no commit or push")
verb("systemd", "list files and symlinks in ~/.config/systemd/user/*wants")
verb("unwanted", "list paths that should not exist in ~; status warns if they do", dry=True).add_argument("files", nargs="+", metavar="PATH")
wp = verb("watch", "report files in ~ that match watched patterns but are not in the repo")
w = wp.add_subparsers(dest="action")
w.add_parser("add", help="watch a glob pattern (quote it)").add_argument("pattern", metavar="PATTERN")
ws = w.add_parser("status", help="list matching files that are not in the repo (default)")
w.add_parser("list", help="show the watched patterns")
for p in (wp, ws):  # SUPPRESS: the subparser's default would overwrite `watch --summary status`
    p.add_argument("--summary", action="store_true", default=argparse.SUPPRESS, help="status: print only the number of such files")
verb("remote", "show or set the URL of the remote repo (origin) that push sends to").add_argument("url", nargs="?")

def with_default_verb(argv):  # the first token after the main options (-H, -r) must be a command, otherwise insert "status"
    i = 0
    while i < len(argv):
        if argv[i] in ("-H", "--host", "-r", "--repo"): i += 2
        elif argv[i].startswith(("--host=", "--repo=")): i += 1
        else: break
    if i >= len(argv) or argv[i] not in VERBS + ("-h", "--help"):
        argv = argv[:i] + ["status"] + argv[i:]
    return argv

a = ap.parse_args(with_default_verb(sys.argv[1:]))
for k, v in dict(pull=False, dry_run=False, strict=False, no_commit=False, squash=False, common=False, with_local=False, summary=False).items():
    if not hasattr(a, k): setattr(a, k, v)
a.add = a.files if a.cmd == "add" else None
a.pull, a.status = a.cmd == "pull", a.cmd == "status"

repo_root = Path(a.repo).expanduser().resolve()

if a.cmd == "init":
    if (repo_root / ".git").exists():
        print(f"{repo_root}: already a git repo")
    elif subprocess.run(["git", "init", "-q", "-b", "main", "--", str(repo_root)]).returncode:
        raise SystemExit("failed: git init")
    else:
        print(f"created {repo_root}")
    git = ["git", "-C", str(repo_root), "remote"]
    cur = subprocess.run([*git, "get-url", "origin"], capture_output=True, text=True).stdout.strip()
    if cur:
        print(f"origin: {cur} (change with: dotsync remote URL)")
        raise SystemExit
    try:
        url = input("URL of origin (empty to skip): ").strip()
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("\nno answer, origin not set")
    if not url:
        print("origin not set (later: dotsync remote URL)")
    elif subprocess.run([*git, "add", "origin", url]).returncode:
        raise SystemExit("failed: git remote")
    else:
        print(f"origin: {url}")
    raise SystemExit

if not (repo_root / ".git").exists():
    raise SystemExit(f"{repo_root}: not a git repo (create it with dotsync init, or use --repo or $DOTSYNC_REPO)")
root = repo_root / "hosts" / a.host
common = repo_root / "common"
unwanted_list = repo_root / "unwanted"  # paths relative to ~ that should not exist there, one per line, shared by all hosts
watch_list = repo_root / "watch"  # glob patterns relative to ~, same format

def read_list(path):
    lines = path.read_text().splitlines() if path.exists() else []
    return [l for l in lines if l and not l.startswith("#")]

def is_ignored(path):
    return subprocess.run(["git", "-C", str(repo_root), "check-ignore", "-q", "--", str(path.relative_to(repo_root))]).returncode == 0

def warn_ignored(path):  # a file ignored by the data repo's .gitignore is copied, but git never commits it
    if is_ignored(path):
        print(f"warning: {path.relative_to(repo_root)} is ignored by git (.gitignore): it stays local and will not be committed or pushed")

AREAS = ("common", "hosts", "other")
KINDS = ("added", "changed", "renamed", "deleted")

def area_of(path):
    top = path.split("/", 1)[0]
    return top if top in ("common", "hosts") else "other"

def staged_changes(env=None):  # [(kind, path, old path or None)]; run after `git add -A` (renames are detected only in the index)
    st = subprocess.run(["git", "-C", str(repo_root), "status", "--porcelain", "-z", "-uall"],
                        capture_output=True, text=True, check=True, env=env).stdout.split("\0")
    out, it = [], iter(st)
    for e in it:
        if not e:
            continue
        x, y, path = e[0], e[1], e[3:]
        if x in "RC":  # for a rename/copy the next entry is the old path
            old = next(it, "")
            if x == "C":
                out.append(("added", path, None))
            elif area_of(old) == area_of(path):
                out.append(("renamed", path, old))
            else:  # moved between common/, hosts/ and the rest
                out += [("deleted", old, None), ("added", path, None)]
        elif "D" in (x, y):
            out.append(("deleted", path, None))
        elif x == "A" or e[:2] == "??":
            out.append(("added", path, None))
        else:
            out.append(("changed", path, None))
    return out

def print_sections(changes, extra=(), notes={}):  # changes: {path: (kind, old path)}; extra: [(kind, path)] not to be committed
    for area in AREAS:
        mine = {p: c for p, c in changes.items() if area_of(p) == area}
        rest = [x for x in extra if area_of(x[1]) == area]
        if not (mine or rest):
            continue
        print(f"{area}: {summarize(k for k, _ in mine.values()) or 'nothing to commit'}")
        rows = [(kind, (f"{old} -> " if old else "") + path + (f"  ({notes[path]})" if path in notes else "") + tag(repo_root / path))
                for path, (kind, old) in sorted(mine.items(), key=lambda x: Path(x[0]))]  # by path components, as elsewhere + [(kind, path + tag(repo_root / path)) for kind, path in rest]
        titles = {"missing": "missing (not in ~, not committed)", "ignored": "ignored (differs in ~, never committed)"}
        for kind in KINDS + ("missing", "ignored"):  # one sub-heading per kind, same order as the summary
            names = [text for k, text in rows if k == kind]
            if names:
                print(f"  {titles.get(kind, kind)}:", *names, sep="\n    ")

def summarize(kinds):  # "1 added, 2 changed"
    kinds = list(kinds)
    return ", ".join(f"{kinds.count(k)} {k}" for k in KINDS if k in kinds)

def confirm(question):  # default yes
    while True:
        try:
            reply = input(question).strip().lower()
        except (EOFError, KeyboardInterrupt):
            raise SystemExit("\nno answer, aborted")
        if reply in ("", "y", "yes"):
            return True
        if reply in ("n", "no"):
            return False

def repo_files():  # rel -> file in the repo; hosts/<host>/ overrides common/
    files = {}
    for base in (common, root):
        for p in sorted(base.rglob("*")):  # sorted: .gitignore.dotsync wins over a plain .gitignore next to it
            if (p.is_symlink() or p.is_file()) and p.name != ".gitkeep":
                rel = p.relative_to(base)
                files[rel.with_name(".gitignore") if p.name == GITIGNORE_STORED else rel] = p
    return files

def untracked_matches(pat, files):  # files and symlinks in ~ matching a watched pattern that are not in the repo
    found = {Path(m) for m in glob.glob(pat, root_dir=Path.home(), recursive=True, include_hidden=True)}
    return [p for p in (Path.home() / rel for rel in sorted(found - files.keys()))
            if (p.is_symlink() or p.is_file()) and repo_root not in Path(os.path.realpath(p)).parents]

if a.cmd == "remote":
    git = ["git", "-C", str(repo_root), "remote"]
    cur = subprocess.run([*git, "get-url", "origin"], capture_output=True, text=True).stdout.strip()
    if not a.url:
        print(cur or "no remote set (use: dotsync remote URL)")
    elif subprocess.run([*git, "set-url" if cur else "add", "origin", a.url]).returncode:
        raise SystemExit("failed: git remote")
    else:
        print(f"origin: {cur or '(none)'} -> {a.url}")
    raise SystemExit

if a.cmd == "systemd":
    base = Path.home() / ".config/systemd/user"
    for p in sorted(base.glob("*wants/*")):
        rel = p.relative_to(base)
        print(f"{rel} -> {os.readlink(p)}" + ("" if p.exists() else "  (dangling)") + tag(p) if p.is_symlink() else f"{rel}  ({'dir' if p.is_dir() else 'file'})")
    raise SystemExit

if a.cmd == "add":
    if a.watched is not None:
        patterns = read_list(watch_list)
        if not 1 <= a.watched <= len(patterns):
            raise SystemExit(f"--watched {a.watched}: no such pattern ({len(patterns)} watched, see: dotsync watch list)")
        matches = untracked_matches(patterns[a.watched - 1], repo_files())
        if not matches:
            print(f"{Path.home() / patterns[a.watched - 1]}: all matching files are in the repo")
        a.add += [str(p) for p in matches if str(p) not in a.add]
    elif not a.add:
        raise SystemExit("nothing to add (give FILE or --watched N)")
    for f in a.add:
        src = Path(os.path.abspath(os.path.expanduser(f)))  # abspath: do not resolve symlinks
        try:
            rel = src.relative_to(Path.home())
        except ValueError:
            raise SystemExit(f"{src}: outside {Path.home()}")
        if repo_root in (*src.parents, *Path(os.path.realpath(src)).parents):  # also a symlink pointing into the repo
            raise SystemExit(f"{src}: part of the data repo itself")
        if not (src.is_symlink() or src.is_file()):
            raise SystemExit(f"{src}: not a file or symlink (add directories file by file)")
        base = common if a.common else root
        if a.common and any(part.endswith(".local") and part != ".local" for part in rel.parts):  # file or a directory above it (below ~); not ~/.local itself
            print(f"warning: {src}: a *.local file or directory in the path suggests it is specific to this host and should be added without --common")
            if not a.dry_run and confirm(f"add it to hosts/{a.host}/ instead? [Y/n] "):
                base = root
        dst = base / (rel.with_name(GITIGNORE_STORED) if rel.name == ".gitignore" else rel)
        print(f"{'[dry-run] ' if a.dry_run else ''}{src} -> {dst}" + ("  (will overwrite)" if dst.exists() else "") + tag(src))
        warn_ignored(dst)
        if not a.dry_run:
            put(src, dst)
    raise SystemExit

if a.pull:  # update the clone first; if that fails, say so and carry on with what is already there
    if a.dry_run:
        print("[dry-run] git pull --ff-only")
    else:
        r = subprocess.run(["git", "-C", str(repo_root), "pull", "--ff-only"], capture_output=True, text=True)
        out = (r.stderr if r.returncode else r.stdout).strip()
        print(f"git pull failed, continuing with the local repo:\n{out}" if r.returncode else f"git pull: {out}")

files = repo_files()

if a.cmd == "watch":
    if a.summary and a.action in ("add", "list"):
        raise SystemExit(f"--summary does not apply to watch {a.action}")
    if a.action == "add":
        src = Path(os.path.abspath(os.path.expanduser(a.pattern)))
        try:
            rel = str(src.relative_to(Path.home()))
        except ValueError:
            raise SystemExit(f"{src}: outside {Path.home()}")
        if rel == ".":
            raise SystemExit(f"{src}: that is the home directory itself")
        if rel in read_list(watch_list):
            print(f"{src}: already watched")
        else:
            watch_list.write_text("".join(f"{p}\n" for p in (watch_list.read_text().splitlines() if watch_list.exists() else []) + [rel]))
            print(f"{src} -> {watch_list}")
        raise SystemExit
    patterns = read_list(watch_list)
    if not (patterns or a.summary):
        raise SystemExit("nothing watched (use: dotsync watch add PATTERN)")
    if a.action == "list":
        print(*(f"{n}. {Path.home() / pat}" for n, pat in enumerate(patterns, 1)), sep="\n")
        raise SystemExit
    unlisted = set()  # a file matching several patterns counts once
    for n, pat in enumerate(patterns, 1):  # n: position in the whole list (add --watched N), so skipped patterns leave gaps
        missing = untracked_matches(pat, files)
        unlisted.update(missing)
        if missing and not a.summary:
            print(f"{n}. {Path.home() / pat}", *(f"{p}{tag(p)}" for p in missing), sep="\n     ")
    if a.summary:
        print(f"watched files not in the repo: {len(unlisted)}")
    elif not unlisted:
        print("all matching files are in the repo")
    raise SystemExit

if not files:
    raise SystemExit(f"no files in {common} and {root}")

if a.cmd == "unwanted":
    listed, new = read_list(unwanted_list), []
    for f in a.files:
        src = Path(os.path.abspath(os.path.expanduser(f)))
        try:
            rel = src.relative_to(Path.home())
        except ValueError:
            raise SystemExit(f"{src}: outside {Path.home()}")
        if rel == Path("."):
            raise SystemExit(f"{src}: that is the home directory itself")
        if any(rel == f or rel in f.parents for f in files):  # the path itself or something under it
            raise SystemExit(f"{src}: tracked in the repo (or contains tracked files); remove them first with dotsync rm")
        if str(rel) in listed + new:
            print(f"{src}: already listed{tag(src)}")
        else:
            new.append(str(rel))
            print(f"{'[dry-run] ' if a.dry_run else ''}{src} -> {unwanted_list}{tag(src)}")
    if new and not a.dry_run:
        unwanted_list.write_text("".join(f"{p}\n" for p in (unwanted_list.read_text().splitlines() if unwanted_list.exists() else []) + new))
    raise SystemExit

if a.status:  # what `push` would commit, per area; touches neither the repo's index nor any file
    with tempfile.TemporaryDirectory() as tmp:  # stage into a throw-away index so that renames are detected
        index = Path(tmp) / "index"
        real = repo_root / subprocess.run(["git", "-C", str(repo_root), "rev-parse", "--git-path", "index"],
                                          capture_output=True, text=True, check=True).stdout.strip()
        if real.exists():
            shutil.copy2(real, index)
        env = {**os.environ, "GIT_INDEX_FILE": str(index)}
        subprocess.run(["git", "-C", str(repo_root), "add", "-A"], env=env, check=True)
        changes = {path: (kind, old) for kind, path, old in staged_changes(env)}
    notes, extra = {}, []  # extra: files push would not commit
    for rel, repo in sorted(files.items()):
        home, path = Path.home() / rel, str(repo.relative_to(repo_root))
        if not (home.exists() or home.is_symlink()):
            extra.append(("missing", path))
        elif not same(home, repo, a.strict):
            if is_ignored(repo):
                extra.append(("ignored", path))
            else:
                changes.setdefault(path, ("changed", None))
                notes[path] = "differs in ~"
    for path in read_list(unwanted_list):
        if os.path.lexists(Path.home() / path):  # also a dangling symlink
            print(f"warning: ~/{path} exists, but it is listed in {unwanted_list} as a file that should not{tag(Path.home() / path)}")
    print_sections(changes, extra, notes)
    if not (changes or extra):
        print("no changes")
    raise SystemExit

if a.cmd == "rm":  # remove from the repo (hosts/ before common/), then only commit + push
    removed = []  # repo-relative paths: the only thing rm commits
    for f in a.files:
        src = Path(os.path.abspath(os.path.expanduser(f)))
        try:
            repo = files[src.relative_to(Path.home())]
        except (ValueError, KeyError):
            raise SystemExit(f"{src}: not in the repo")
        print(f"{'[dry-run] ' if a.dry_run else ''}rm {repo.relative_to(repo_root)}" + (f" and {src}" if a.with_local else "") + tag(repo))
        if not a.dry_run:
            repo.unlink()
            removed.append(str(repo.relative_to(repo_root)))
            if a.with_local:
                src.unlink(missing_ok=True)
            for d in repo.parents:  # clean up empty directories (git does not track them)
                try: d.rmdir()
                except OSError: break
    files = {}

for rel, repo in sorted(files.items()):
    home = Path.home() / rel
    src, dst = (repo, home) if a.pull else (home, repo)
    if not (src.exists() or src.is_symlink()):
        print(f"skipped (source missing): {src}")  # a symlink counts as present, so never a link
    elif not (dst.exists() or dst.is_symlink()) or not same(src, dst, a.strict):
        print(f"{'[dry-run] ' if a.dry_run else ''}{src} -> {dst}{tag(src)}")
        if a.cmd == "push":
            warn_ignored(dst)
        if not a.dry_run:
            put(src, dst)

if a.pull:  # the `dotsync` command itself lives outside the data repo: link it if missing
    link = Path.home() / ".local/bin/dotsync"
    me = Path(__file__).resolve()
    if not (link.exists() or link.is_symlink()):
        print(f"{'[dry-run] ' if a.dry_run else ''}link {link} -> {me}")
        if not a.dry_run:
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(me)
    if link.parent not in [Path(os.path.expanduser(d)) for d in os.environ.get("PATH", "").split(os.pathsep)]:
        print(f"note: {link.parent} is not in $PATH, so the `dotsync` command will not be visible; "
              f"add it, e.g. in ~/.zshrc: export PATH=\"$HOME/.local/bin:$PATH\"")

def git_run(*args, capture=False):
    r = subprocess.run(["git", "-C", str(repo_root), *args], capture_output=capture, text=True)
    if r.returncode:
        raise SystemExit(f"failed: git {' '.join(args[:2])} (files are already copied; fix it and run again)")
    return r.stdout.strip() if capture else None

if not (a.dry_run or a.pull or a.no_commit):  # commit + push everything git sees as changed (file copies, README...)
    has_upstream = subprocess.run(["git", "-C", str(repo_root), "rev-parse", "@{u}"], capture_output=True).returncode == 0
    target = "origin"  # where the first push goes (and sets the upstream)
    if not has_upstream:
        remotes = git_run("remote", capture=True).split()
        if target not in remotes:  # offer the remotes that do exist, before anything is committed
            target = next((r for r in remotes if confirm(f"no upstream and no origin; push to remote {r}? [Y/n] ")), None)
            if not target:
                raise SystemExit("no remote to push to; run: dotsync remote URL (or use --no-commit)")
    if a.cmd == "rm":  # commit only the removed files; other changes in the repo (staged or not) wait for push
        git_run("--literal-pathspecs", "rm", "-q", "-f", "--cached", "--ignore-unmatch", "--", *removed)
        head = subprocess.run(["git", "--literal-pathspecs", "-C", str(repo_root), "ls-tree", "-r", "-z", "--name-only", "HEAD", "--", *removed],
                              capture_output=True, text=True)  # fails in a repo without commits
        gone = [p for p in head.stdout.split("\0") if p]  # a file added but never committed leaves nothing to commit
        changes = [("deleted", p, None) for p in gone]
    else:
        git_run("add", "-A")  # stage first: git detects renames only between the index and HEAD
        changes, gone = staged_changes(), []
    summary = "; ".join(f"{area}: {summarize(k for k, p, _ in changes if area_of(p) == area)}"
                        for area in AREAS if any(area_of(p) == area for _, p, _ in changes))
    if summary:
        git_run("--literal-pathspecs", "commit", "-q", "-m", f"Update dotfiles: {summary}", *(["--", *gone] if gone else []))
        print_sections({path: (kind, old) for kind, path, old in changes})  # every committed file, not only those copied from ~
    if subprocess.run(["git", "-C", str(repo_root), "rev-parse", "-q", "--verify", "HEAD"], capture_output=True).returncode:
        raise SystemExit  # no commits at all: nothing to push
    squash = a.squash and int(git_run("rev-list", "--count", "HEAD", capture=True)) > 1
    if squash:  # new parentless commit with the same tree; reset --soft touches neither files nor the index
        git_run("reset", "-q", "--soft", git_run("commit-tree", "HEAD^{tree}", "-m", "Dotfiles", capture=True))
    unpushed = not has_upstream or int(git_run("rev-list", "--count", "@{u}..HEAD", capture=True)) > 0  # e.g. an earlier push failed
    if summary or squash or unpushed:
        git_run("push", "-q", *(["--force-with-lease"] if squash else []), *([] if has_upstream else ["-u", target, "HEAD"]))
        print(("commit + squash + push: " if squash else "commit + push: ") + (summary or "no file changes"))
