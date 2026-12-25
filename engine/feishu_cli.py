"""Official CLI 1.0.101. A named OS-account profile owns all Feishu credentials."""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from engine.json_codec import canonical_dumps
from engine.pi_host.interaction import confirm

VERSION = "1.0.101"
MESSAGE = "im.message.receive_v1"
COMMENT = "drive.notice.comment_add_v1"
# Only declared shortcut arguments can cross the host. No raw API, auth,
# profile, local I/O or shell arguments from Pi.
READS = {
    "docs +search": "query page-size page-token filter",
    "docs +fetch": "doc doc-format detail scope keyword revision-id start-block-id end-block-id",
    "wiki +node-get": "node-token space-id",
    "sheets +workbook-info": "spreadsheet-token",
    "sheets +cells-get": "spreadsheet-token sheet-id sheet-name range include max-chars",
    "base +table-list": "base-token",
    "base +field-list": "base-token table-id",
    "base +record-list": "base-token table-id view-id field-id filter-json sort-json offset limit",
    "im +messages-search": "query chat-id sender start end page-token page-size",
    "im +messages-mget": "message-ids",
    "contact +get-user": "user-id",
    "contact +search-user": "query page-size",
    "task +get-my-tasks": "query page-limit",
    "drive +list-comments": "token type page-size page-token",
    "drive +download": "file-token",
}
WRITES = {
    "docs +create": "title content doc-format parent-token",
    "docs +update": "doc command content doc-format revision-id pattern block-id start-block-id end-block-id",
    "sheets +workbook-create": "title values folder-token",
    "sheets +cells-set": "spreadsheet-token sheet-id sheet-name range cells allow-overwrite",
    "base +record-upsert": "base-token table-id record-id json",
    "base +record-batch-create": "base-token table-id json",
    "base +record-batch-update": "base-token table-id json",
    "im +messages-send": "chat-id user-id text",
    "im +messages-reply": "message-id text",
    "drive +upload": "folder-token name",
}
COMMANDS = READS | WRITES


class Unavailable(Exception):
    pass


def executable():
    configured = os.getenv("DBFOX_LARK_CLI")
    path = (
        Path(configured)
        if configured
        else (Path(os.getenv("APPDATA", "")) / "npm/node_modules/@larksuite/cli/bin/lark-cli.exe")
    )
    if not path.is_absolute() or path.name not in ("lark-cli.exe", "lark-cli") or not path.is_file():
        raise Unavailable("请安装官方 lark-cli 1.0.101 或设置 DBFOX_LARK_CLI 原生程序绝对路径。")
    return str(path)


def options():
    # No Sidecar token, API keys, project cwd, profiles from environment or shell.
    env = {
        k: os.environ[k]
        for k in (
            "SYSTEMROOT",
            "WINDIR",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "HOME",
            "TEMP",
            "TMP",
        )
        if k in os.environ
    }
    return dict(env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def call(profile, args, *, cwd=None, body=None, raw=False):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", profile):
        raise Unavailable("请输入命名配置。")
    binary = executable()
    try:
        result = subprocess.run(
            [binary, "--profile", profile, *args],
            cwd=cwd or Path(binary).parent,
            input=(body or "").encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=90,
            **options(),
        )
        if result.returncode:
            raise Unavailable("飞书命令未成功，请核对身份、权限和参数。写操作请先核对远端结果，勿直接重试。")
        if raw:
            return result.stdout.decode().strip()
        output = json.loads(result.stdout)
        if not isinstance(output, dict) or output.get("ok") is False or output.get("code", 0) != 0:
            raise ValueError()
        return output
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise Unavailable("飞书返回异常或超时，结果未知，请核对远端后处理。") from None


def identity(profile, bot=False):
    if call(profile, ["--version"], raw=True) != "lark-cli version " + VERSION:
        raise Unavailable("需要官方 lark-cli " + VERSION)

    def check(role):
        data = call(profile, ["whoami", "--as", role])
        if (
            data.get("available") is not True
            or data.get("identity") != role
            or data.get("profile") != profile
            or data.get("brand") != "feishu"
        ):
            raise Unavailable("飞书身份不可用，请在官方 CLI 中检查命名配置与授权。")
        return data

    user = check("user")
    peer = (user.get("onBehalfOf") or {}).get("openId", "")
    app = user.get("appId", "")
    if not re.fullmatch(r"ou_[\w-]+", peer) or not re.fullmatch(r"cli_[\w-]+", app):
        raise Unavailable("无法识别飞书应用和用户。")
    if bot and check("bot").get("appId") != app:
        raise Unavailable("机器人与用户应用不一致。")
    return app, peer


def verify(link, bot=False):
    if verified_identity(link["profile"], bot) != (link["app"], link["peer"]):
        raise Unavailable("飞书配置身份已变化，请断开后重新授权。")


def verified_identity(profile, bot=False):
    app, peer = identity(profile, bot)
    status = call(profile, ["auth", "status", "--verify", "--json"])
    roles = status.get("identities", {})
    user = roles.get("user", {})
    if (
        status.get("appId") != app
        or user.get("openId") != peer
        or user.get("verified") is not True
        or bot
        and roles.get("bot", {}).get("verified") is not True
    ):
        raise Unavailable("飞书在线身份核验未通过，请检查网络和登录授权。")
    return app, peer


def send(link, key, text):
    uid = sha256((link["id"] + key).encode()).hexdigest()[:40]
    call(
        link["profile"],
        [
            "im",
            "+messages-send",
            "--as",
            "bot",
            "--user-id",
            link["peer"],
            "--idempotency-key",
            uid,
            "--text",
            "-",
        ],
        body=text,
    )


def arguments(command, flags):
    allowed = COMMANDS[command].split()
    args = [*command.split(), "--as", "user"]
    body = None
    for name, value in flags.items():
        if name not in allowed or not isinstance(value, str) or "\0" in value:
            raise ValueError()
        if name in ("text", "content"):
            body = value
            value = "-"
        elif value.strip().startswith("@") or value.strip() == "-":
            raise ValueError()
        args.append("--" + name + "=" + value)
    return args, body


def execute(link, request, run_id, host, guard, workspace, claim):
    """One confirmed foreground operation. The CLI sees only staged files."""
    command = request["command"]
    if command not in COMMANDS:
        raise ValueError()
    if request.get("help"):
        return call(link["profile"], [*command.split(), "--help"], raw=True)
    flags = request.get("flags", {})
    args, body = arguments(command, flags)
    transfer = command in ("drive +upload", "drive +download")
    if transfer != bool(request.get("path")):
        raise ValueError()
    with tempfile.TemporaryDirectory(prefix="dbfox-office-") as directory:
        details = {"用户": link["peer"], "应用": link["app"], "操作": command, "参数": flags}
        if transfer:
            target = workspace(request["path"])
            if target.suffix and not re.fullmatch(r"\.[a-zA-Z0-9]{1,10}", target.suffix):
                raise ValueError()
            staged = Path(directory) / ("transfer" + target.suffix)
            details["项目文件"] = request["path"]
            if command == "drive +upload":
                if not target.is_file():
                    raise ValueError()
                digest = sha256()
                with target.open("rb") as source, staged.open("xb") as out:
                    while chunk := source.read(1024 * 1024):
                        host.control.checkpoint()
                        digest.update(chunk)
                        out.write(chunk)
                details.update(sha256=digest.hexdigest(), bytes=staged.stat().st_size)
                args += ["--file", staged.name]
                if "name" not in flags:
                    args += ["--name", target.name]
            else:
                if target.exists():
                    raise ValueError()
                args += ["--output", staged.name]
        if not confirm(
            run_id,
            host,
            {
                "title": "飞书 · " + ("写入或外发" if command in WRITES else "读取并交给当前模型"),
                "message": json.dumps(details, ensure_ascii=False, indent=2),
            },
        ):
            return "用户拒绝，停止操作。"
        verify(link)
        guard()
        host.control.checkpoint()
        if command in WRITES:
            signature = sha256(canonical_dumps(details).encode()).hexdigest()
            claim(signature, False)
        result = call(link["profile"], args, cwd=directory, body=body)
        if command in WRITES:
            claim(signature, True)
        guard()
        host.control.checkpoint()
        if command == "drive +download":
            if workspace(request["path"]) != target or not staged.is_file():
                raise ValueError()
            with target.open("xb") as out, staged.open("rb") as source:
                shutil.copyfileobj(source, out)
            return canonical_dumps({"saved": request["path"], "bytes": target.stat().st_size})
        output = canonical_dumps(result)
        if len(output) > 48000:
            return output[:48000] + "\n[truncated: narrow range or paginate]"
        return output
