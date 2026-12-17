import asyncio
import html
import io
import re
import time
from urllib.parse import quote

from telegram import Update
from telegram.error import TimedOut
from telegram.ext import CommandHandler, ContextTypes

from extensions.common import Progress

API = "https://api.github.com/repos/{owner}/{repo}"
CODELOAD = "https://codeload.github.com/{owner}/{repo}/zip/refs/heads/{branch}"
MAX_ZIP = 49 * 1024 * 1024


def _parse_repo(text: str):
    # Drop query/fragment: github.com/user/repo?tab=readme
    text = text.strip().split("?")[0].split("#")[0]
    m = re.match(
        r"^(?:https?://)?(?:www\.)?github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?(?:/(.*))?$",
        text, re.IGNORECASE)
    if m:
        owner = m.group(1)
        repo, _, at_branch = m.group(2).partition("@")
        if len(owner) > 39 or len(repo) > 100 or len(at_branch) > 255:
            return None
        if at_branch:
            return owner, repo, at_branch
        rest = (m.group(3) or "").strip("/")
        branch = None
        if rest:
            parts = rest.split("/")
            if parts[0] in ("tree", "blob") and len(parts) > 1:
                if parts[0] == "tree":
                    # Branch names can contain slashes: whole rest is the branch.
                    branch = "/".join(parts[1:])
                else:
                    # /blob/<branch>/<file...>: only first segment is the branch.
                    branch = parts[1]
        return owner, repo, branch
    # owner/repo@branch — the Mini App canonical form.
    m = re.fullmatch(
        r"([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+?)(?:\.git)?"
        r"(?:@([\w./-]+))?", text)
    if m:
        if len(m.group(1)) > 39 or len(m.group(2)) > 100 or \
                len(m.group(3) or "") > 255:
            return None
        return m.group(1), m.group(2), m.group(3)
    return None


def _repo_info(owner: str, repo: str):
    import requests
    from extensions.common import github_headers
    try:
        r = requests.get(
            API.format(owner=quote(owner, safe=""),
                       repo=quote(repo, safe="")),
            headers=github_headers(),
            timeout=20)
    except Exception as e:
        raise RuntimeError(
            "GitHub didn't answer — check the connection and try "
            "again.") from e
    if r.status_code == 404:
        raise RuntimeError(
            f"Repo {owner}/{repo} not found — check the name, or "
            "it may be private.")
    if r.status_code == 401:
        raise RuntimeError(
            "GitHub rejected the saved token — check "
            "private owner setup (create a fresh token if needed; "
            "never send it in chat).")
    if r.status_code in (403, 429):
        return None  # rate-limited: caller falls back to main/master
    if r.status_code != 200:
        return None
    try:
        d = r.json()
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    if d.get("private"):
        raise RuntimeError(
            f"Repo {owner}/{repo} is private — I can only download "
            "public repos.")
    return d


def _download_zip(owner: str, repo: str, branch: str, progress_cb=None) -> bytes:
    import requests
    from extensions.common import github_headers
    branch_path = "/".join(quote(seg, safe="")
                            for seg in branch.split("/"))
    try:
        r = requests.get(
            CODELOAD.format(owner=quote(owner, safe=""),
                            repo=quote(repo, safe=""),
                            branch=branch_path),
            headers=github_headers(),
            stream=True, timeout=60)
    except Exception as e:
        raise RuntimeError(
            "GitHub didn't answer — check the connection and try "
            "again.") from e
    if r.status_code == 404:
        r.close()
        raise RuntimeError(
            f"Branch '{branch}' doesn't exist in {owner}/{repo}.")
    if r.status_code != 200:
        r.close()
        raise RuntimeError(
            f"GitHub returned an error ({r.status_code}). Try again.")
    buf = io.BytesIO()
    total = 0
    try:
        expected = int(r.headers.get("content-length") or 0)
    except (TypeError, ValueError):
        expected = 0
    if expected > MAX_ZIP:
        r.close()
        raise RuntimeError(
            "That repo's ZIP is over 50 MB — Telegram bots "
            "can't send files that big.")
    deadline = time.time() + 300  # total cap, not just read timeout
    try:
        for chunk in r.iter_content(chunk_size=65536):
            if not chunk:
                continue
            total += len(chunk)
            if progress_cb:
                progress_cb(total, expected)
            if time.time() > deadline:
                raise RuntimeError(
                    "Download too slow — stopped after 5 minutes. "
                    "Try again when your data is faster.")
            if total > MAX_ZIP:
                raise RuntimeError(
                    f"That repo's ZIP is over 50 MB — Telegram bots "
                    "can't send files that big.")
            buf.write(chunk)
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"Download failed: {e}") from e
    finally:
        r.close()
    data = buf.getvalue()
    if data[:2] != b"PK":
        raise RuntimeError(
            "GitHub didn't return a ZIP file. Try again.")
    return data


def _git_fetch(url: str, branch_arg: str, progress_cb=None):
    parsed = _parse_repo(url)
    if not parsed:
        raise RuntimeError(
            "I couldn't read that repo link. Send a GitHub URL "
            "like https://github.com/user/repo (or user/repo).")
    owner, repo, url_branch = parsed
    info = _repo_info(owner, repo)
    branch = branch_arg or url_branch
    guessed_default = False
    if not branch:
        branch = (info or {}).get("default_branch") or "main"
        guessed_default = True
    try:
        data = _download_zip(owner, repo, branch, progress_cb)
    except RuntimeError as e:
        # Default-branch guess was wrong: try the other common one.
        if guessed_default and "doesn't exist" in str(e):
            fallback = "master" if branch == "main" else "main"
            data = _download_zip(owner, repo, fallback, progress_cb)
            branch = fallback
        else:
            raise
    return data, owner, repo, branch, info


def _repo_card_png(owner, repo, branch, info, size_mb):
    from extensions.common import render_card
    def _count(key):
        v = info.get(key) if isinstance(info, dict) else None
        return f"{v:,}" if isinstance(v, (int, float)) else "0"
    rows = [("Branch", str(branch)), ("ZIP Size", f"{size_mb:.2f} MB")]
    if info:
        rows.append(("Stars", _count("stargazers_count")))
        rows.append(("Forks", _count("forks_count")))
        if info.get("language"):
            rows.append(("Language", str(info["language"])))
        if info.get("open_issues_count") is not None:
            rows.append(("Open Issues", _count("open_issues_count")))
    return render_card(f"{owner}/{repo}", subtitle="GitHub Repository",
                       rows=rows, badge="GITHUB",
                       accent=(167, 139, 250))


async def git_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "🐙 <b>GitHub Repo ZIP</b>\n\n"
            "Usage: <code>/git https://github.com/user/repo</code>\n"
            "With branch: <code>/git https://github.com/user/repo dev</code>\n\n"
            "Downloads any public repository as a ZIP. "
            "<code>user/repo</code> shorthand works too, and so do "
            "links with extra parts like /tree/main.",
            parse_mode="HTML")
        return
    url = context.args[0]
    if len(context.args) > 2:
        await update.message.reply_text(
            "🐙 <b>GitHub Repo ZIP</b>\n\n"
            "Usage: <code>/git &lt;repo link&gt; [branch]</code>",
            parse_mode="HTML")
        return
    branch_arg = context.args[1] if len(context.args) > 1 else ""
    if len(branch_arg) > 255:
        await update.message.reply_text("❌ That branch name is too long.")
        return
    parsed = _parse_repo(url)
    if parsed:
        info_line = (f'<a href="https://github.com/'
                     f'{quote(parsed[0])}/{quote(parsed[1])}">Repo Link</a>')
        if branch_arg or parsed[2]:
            info_line += (f"\nBranch: <code>"
                          f"{html.escape(branch_arg or parsed[2])}</code>")
    else:
        info_line = html.escape(url[:80])
    progress = await Progress.send(
        update.message, "📦 <b>Downloading repo…</b>", info_line)
    progress.stage("🔎 Fetching repo info…")

    def _progress(done, total):
        progress.set(done, total)
        progress.stage("📦 Downloading ZIP…" if not total else "")

    try:
        data, owner, repo, branch, info = await asyncio.to_thread(
            _git_fetch, url, branch_arg, _progress)
        safe_branch = re.sub(r"[^A-Za-z0-9_.-]", "-", branch)[:80]
        safe_repo = re.sub(r"[^A-Za-z0-9_.-]", "-", repo)[:100]
        name = f"{safe_repo}-{safe_branch}.zip"
        caption = (f"📦 <b>Name:</b> {html.escape(owner)}/"
                   f"{html.escape(repo)}\n"
                   f"<b>Branch:</b> <code>{html.escape(branch)}</code>\n"
                   f'<a href="https://github.com/'
                   f'{quote(owner)}/{quote(repo)}">Repo Link</a>')
        if info:
            def _n(key):
                v = info.get(key)
                return f"{v:,}" if isinstance(v, (int, float)) else "0"
            caption += (f"\nStars: <code>{_n('stargazers_count')}</code>"
                        f" · Forks: <code>{_n('forks_count')}</code>")
            desc = str(info.get("description") or "").strip()
            if desc:
                caption += f"\n\n{html.escape(desc[:150])}"
        size_mb = len(data) / (1024 * 1024)
        caption += f"\n\nZIP size: <code>{size_mb:.2f} MB</code>"
        progress.stage("📤 Uploading…")
        # Repo card above the ZIP; caption carries everything if it fails.
        try:
            png = await asyncio.to_thread(
                _repo_card_png, owner, repo, branch, info, size_mb)
        except Exception:
            png = None
        if png:
            try:
                await update.message.reply_photo(
                    io.BytesIO(png), caption=caption,
                    parse_mode="HTML",
                    read_timeout=60, write_timeout=120,
                    connect_timeout=30, pool_timeout=30)
                caption = (f"📦 <b>{html.escape(owner)}/"
                           f"{html.escape(repo)}</b> · "
                           f"<code>{html.escape(branch)}</code> · "
                           f"{size_mb:.2f} MB")
            except Exception:
                pass
        for attempt in range(2):
            try:
                await update.message.reply_document(
                    document=io.BytesIO(data), filename=name,
                    caption=caption, parse_mode="HTML",
                    read_timeout=120, write_timeout=300,
                    connect_timeout=30, pool_timeout=30)
                break
            except TimedOut:
                if attempt == 1:
                    raise RuntimeError(
                        "Upload timed out — the connection is too "
                        "slow for this ZIP right now. Try again "
                        "when your data is faster.")
        await progress.finish()
    except Exception as e:
        await progress.fail(html.escape(f"❌ {e}"))


def register(app):
    app.add_handler(CommandHandler("git", git_cmd))
