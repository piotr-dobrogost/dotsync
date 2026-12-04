# dotsync

A tool for keeping the config files from your home directory in a git repository. The data repo (by default `~/dotfiles`)
stores **copies** of the files; `dotsync` compares them with the live files in `~` and moves changes in both directions:
`push` saves `~` -> repo (with commit and push), `pull` runs `git pull --ff-only` and restores repo -> `~`.
The tool only knows files that already lie in the repo; you add new ones with `add`.
Python standard library and `git` only.

## Data repo

    common/             # files shared by all machines
    hosts/<hostname>/   # files for one machine only; the same file in hosts/ overrides the one in common/

Both trees mirror the layout of `~` (`common/.zshrc` = `~/.zshrc`). The host name comes from `hostname -s` (`-H` changes it).
The data repo is given by `-r PATH`, the `DOTSYNC_REPO` variable, or defaults to `~/dotfiles`.

A file ignored by the data repo's `.gitignore` is still copied between `~` and the repo directory, but git never commits or pushes it,
so other machines do not get it. `add` and `push` print a warning when they copy such a file.

A name ending in `.local` usually means something specific to one machine, so if the file or any directory above it (below `~`;
a name that is exactly `.local`, like `~/.local`, does not count) is named that way, `add --common` prints a warning and asks whether to add the file to
`hosts/<hostname>/` instead (the default answer is yes).

A file named `.gitignore` is stored in the data repo as `.gitignore.dotsync`, so that git does not apply its patterns to the data repo
itself; `dotsync` maps it back to `.gitignore` in `~`.

`dotsync unwanted PATH` records a file, symlink or directory in `~` that should not exist, e.g. an old config file left behind after you moved it.
`status` starts its report with a warning for every such path that exists; nothing is ever deleted. The list is the plain file `unwanted` in the root
of the data repo (paths relative to `~`, one per line, `#` for comments, shared by all hosts); remove a line there to forget a path.
The next `push` commits it. Paths tracked in the repo, or directories containing tracked files, cannot be listed.

`dotsync watch add PATTERN` records a glob pattern of files that should be tracked, e.g. `'~/.config/claude/projects/*/memory/*.md'`
(quote it, so that the shell does not expand it). `dotsync watch status` (or just `dotsync watch`) prints each pattern followed by the files and symlinks in `~` that match
it but are neither in `common/` nor in `hosts/<hostname>/` (patterns with no such files are skipped); nothing is added automatically.
Patterns are numbered by their position in the list (so `status` may skip numbers); `dotsync add --watched N` adds the files reported for
pattern N (`--common` and `-n` work as usual). `*`, `?` and `[...]` also match names starting
with a dot, `**` matches any depth, directories themselves are not listed. The patterns are in the plain file `watch` in the root of the data repo
(relative to `~`, one per line, `#` for comments, shared by all hosts); remove a line there to stop watching. The next `push` commits it.

## Installation

    git clone https://github.com/piotr-dobrogost/dotsync.git ~/dotsync
    git clone <url-of-data-repo> ~/dotfiles
    ~/dotsync/dotsync.py pull -n     # preview: what will be overwritten in ~
    ~/dotsync/dotsync.py pull

`pull` also creates the symlink `~/.local/bin/dotsync` -> `~/dotsync/dotsync.py` (the `dotsync` command) if it does not exist yet.
If `~/.local/bin` is not in `$PATH`, `pull` says so (then add `export PATH="$HOME/.local/bin:$PATH"`, e.g. to `~/.zshrc`).

Starting without a data repo: `~/dotsync/dotsync.py init`, then `add` your files.

## Authentication

`dotsync` has no credentials of its own: `push` and `pull` simply run `git push` / `git pull` in the data repo, so whatever git
is configured to use for `origin` applies. Two usual setups (check or change the URL with `dotsync remote`):

- **SSH remote** (`git@github.com:<user>/<repo>.git`): uses your SSH key or agent, nothing else to configure.
- **HTTPS remote** (`https://github.com/<user>/<repo>.git`): needs a credential helper, otherwise the push fails with a 401. With the GitHub CLI:

      gh auth login
      git config --global credential.https://github.com.helper '!gh auth git-credential'

  Put the second line in a per-machine git config (e.g. a file included from `~/.gitconfig`), not in a file that is shared between hosts.

Git prompts and error messages go straight to the terminal. A failed `push` stops after the files are already copied and committed, so after
fixing the authentication just run `dotsync push` again. A failed `git pull` inside `dotsync pull` is only reported and the restore carries on.

## Commands

    dotsync init                             # create the data repo (branch main) if missing and ask for the URL of origin (empty answer: skip)
    dotsync                                  # = status (the default command): what push would commit, per common, hosts and other
    dotsync push -n                          # preview of refreshing the copies
    dotsync push                             # ~ -> repo: refresh the copies, then commit + push ALL changes in the repo
    dotsync push --no-commit                 # refresh the copies without committing (e.g. to look at git diff first)
    dotsync push --squash                    # like `push`, but flatten the WHOLE history into one commit "Dotfiles" before pushing (--force-with-lease)
    dotsync pull                             # git pull --ff-only (a failure is only reported), then repo -> ~ (use pull -n first; it does not run git pull)
    dotsync add ~/.config/file               # start tracking a new file in hosts/<host>/ (the tool only syncs what is already in the repo)
    dotsync add --common ~/.config/file      # same, but in common/ (shared by all hosts)
    dotsync add --watched 1                  # add all files matching watched pattern 1 that are not in the repo yet (-n: preview)
    dotsync rm ~/.config/file                # stop tracking: remove from the repo (+ commit of just the removal + push), the file in ~ stays
    dotsync rm --with-local ~/.config/file   # same, and also remove the file from ~ (-n: preview, --no-commit: no commit)
    dotsync unwanted ~/.old-config           # warn in status while this file exists in ~ (-n: preview)
    dotsync watch add '~/.config/x/*.conf'   # watch a glob pattern (quoted)
    dotsync watch list                       # show the watched patterns
    dotsync watch status                     # list files matching the watched patterns that are not in the repo
    dotsync watch status --summary           # only the count: "watched files not in the repo: 2" (also: watch --summary)
    dotsync remote                           # show the URL of the repo that `push` sends to (origin); `remote URL` sets it (the first push sets the upstream; without `origin` it asks about the other remotes)
    dotsync systemd                          # list files and symlinks in ~/.config/systemd/user/*wants (what `systemctl --user enable` created)
    dotsync status --strict                  # do not ignore state lines (also: push/pull --strict)
    dotsync -H other_host ...                # a host other than `hostname -s`
    dotsync -r ~/other-repo ...              # a different data repo

Note: plain `dotsync` (no command) writes nothing; use `dotsync push` to refresh the copies and commit.

After committing, `push` lists every committed file in the same sections as `status`, including files changed directly in the repo.

The commit message made by `push` summarizes the counts of added, changed, renamed and deleted files, separately for `common/`, `hosts/`
and everything else, e.g. `Update dotfiles: common: 1 added, 2 changed; hosts: 3 changed, 1 renamed; other: 1 changed`.
A file moved between those three areas counts as deleted in one and added in the other.
A renamed file whose content was edited too still counts as renamed, as long as it stays similar enough to the old one
(git's default threshold is 50% similarity); a bigger rewrite shows up as one deleted and one added file.

`status` prints the sections `common/`, `hosts/` and `other`, each starting with the same summary as in the commit message,
followed by the files grouped under added, changed, renamed and deleted headings. It covers both changes already in the repo and files that differ in `~` (marked "differs in ~").
Files missing in `~` and files ignored by git are listed but not counted, because `push` does not commit them.

## State lines

When comparing, the tool ignores "state" lines (window sizes, histories, toolbar layouts etc.) so it does not report changes
that are not configuration. The patterns live in the `STATE` / `STATE_SECTIONS` dictionaries at the top of the script (global `"*"` and per file).
When a file changed in anything else, it is copied whole. `--strict` turns this filter off.

## Symlinks

Symlinks can be tracked too (`add ~/link`): the repo keeps a symlink and its target is copied verbatim, without resolving.
Comparison, `push` and `pull` then compare link targets, not content. `add` rejects files that belong to the data repo itself.

## License

MIT, see [LICENSE](LICENSE).
