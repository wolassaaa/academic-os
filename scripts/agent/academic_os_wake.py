#!/usr/bin/env python3
"""Pre-run gate for any personal agent that reads Academic OS over MCP (#26).

Standard library only, Python 3.8+, Linux / macOS / Windows. Run it from the agent's scheduler (Hermes
``cron --script``, an OpenClaw trigger script, cron, a systemd timer or Windows Task Scheduler). The last line
printed is always ``{"wakeAgent": true|false, "context": ...}``, the same line the Hermes gate prints, so the agent
(and its model tokens) only run when there is something to say.

Modes
  mail   (default) wake for newly collected mail, a new Google authorization problem, or when Academic OS
         became unreachable (reminded at most once per UNREACHABLE_REMIND_HOURS).
  brief  fetch ``morning_brief`` once a day; wake only when it has content (study blocks, deadlines within
         72 hours, work past due and not submitted, unanswered check-ins, mail to review or a health problem,
         such as no source ever read). The brief text and the blocks to ask about are put in ``context``.

Settings, first found wins for each value:
  url / token  environment ACADEMIC_OS_MCP_URL and ACADEMIC_OS_TOKEN, then the JSON config file
  config file  --config, then $ACADEMIC_OS_AGENT_HOME/config.json (default ~/.academic-os-agent/config.json)
               {"url": "https://host.tailnet.ts.net:8443/mcp", "token": "...", "consumer": "openclaw",
                "on_wake": "optional command run when the agent should wake"}
  consumer     --consumer, then the config file, then "agent"
  state file   --state, then $ACADEMIC_OS_AGENT_HOME/wake-<consumer>-<mode>.json

The token is sent only in the Authorization header. It is never printed, logged, stored in the state file or
passed to the --on-wake command.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

UNREACHABLE_REMIND_HOURS = 6
BACKLOG_RETRY_MINUTES = 30
CONSUMER = re.compile(r'^[a-z][a-z0-9-]{1,31}$')
REDACTED = '<令牌已隐藏>'


def agent_home():
    return Path(os.environ.get('ACADEMIC_OS_AGENT_HOME') or Path.home() / '.academic-os-agent')


def permission_hint(path, platform=None):
    """How to make the config file readable by its owner only."""
    if (platform or os.name) == 'nt':
        return f'icacls "{path}" /inheritance:r /grant:r "%USERNAME%:F"'
    return f'chmod 600 "{path}"'


def loose_permissions(path):
    if os.name == 'nt':
        return False  # ACLs are not visible to the standard library; --check prints the icacls hint instead
    try:
        return bool(path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO))
    except OSError:
        return False


def check_url(url):
    parts = urlsplit(url)
    loopback = parts.hostname in {'127.0.0.1', 'localhost', '::1'}
    if parts.scheme != 'https' and not (parts.scheme == 'http' and loopback):
        raise SystemExit('ACADEMIC_OS_MCP_URL must be an https:// address (plain http only for 127.0.0.1); the token would travel in clear text')
    return url


def settings(config=None, consumer=None):
    """Return (url, token, consumer, on_wake, config_path_or_None)."""
    url, token = os.environ.get('ACADEMIC_OS_MCP_URL'), os.environ.get('ACADEMIC_OS_TOKEN')
    path = Path(config).expanduser() if config else agent_home() / 'config.json'
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
        except ValueError:
            raise SystemExit(f'{path} is not valid JSON')
        if loose_permissions(path):
            print(f'warning: {path} is readable by other users; run: {permission_hint(path)}', file=sys.stderr)
    elif config:
        raise SystemExit(f'Config file not found: {path}')
    url, token = url or data.get('url'), token or data.get('token')
    if not url or not token:
        raise SystemExit(f'ACADEMIC_OS_MCP_URL and ACADEMIC_OS_TOKEN are required (environment, or "url"/"token" in {path})')
    consumer = consumer or data.get('consumer') or 'agent'
    if not CONSUMER.match(consumer):
        raise SystemExit('consumer must be 2-32 lowercase letters, digits or dashes')
    return check_url(url), token, consumer, data.get('on_wake'), (path if path.exists() else None)


def redact(text, token):
    text = str(text)
    return text.replace(token, REDACTED) if token else text


def call_tool(url, token, name, arguments, timeout=20):
    # Stateless gateway: a single tools/call needs no initialize round trip.
    body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': name, 'arguments': arguments}}).encode()
    request = urllib.request.Request(url, data=body, method='POST', headers={
        'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json',
        'Accept': 'application/json, text/event-stream', 'MCP-Protocol-Version': '2025-06-18'})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        text = response.read().decode('utf-8')
    if not text.lstrip().startswith('{'):  # an SSE answer: the JSON-RPC reply is the last data line
        text = [line[5:].strip() for line in text.splitlines() if line.startswith('data:')][-1]
    reply = json.loads(text)
    if 'error' in reply:
        raise RuntimeError(reply['error'].get('message', 'mcp_error'))
    result = reply['result']
    if result.get('isError'):
        raise RuntimeError(result['content'][0].get('text', 'tool_error') if result.get('content') else 'tool_error')
    if result.get('structuredContent') is not None:
        payload = result['structuredContent']
        return payload.get('result', payload)
    return json.loads(result['content'][0]['text'])


def load_state(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def save_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state), encoding='utf-8')


def throttled(state, key, now):
    last = state.get(key)
    if last is None or now - last >= UNREACHABLE_REMIND_HOURS * 3600:
        state[key] = now
        return True
    return False


def fetch(url, token, state, name, arguments, now):
    """Call one tool; on failure return (None, reminder-or-None) with reminders throttled."""
    try:
        payload = call_tool(url, token, name, arguments)
    except (urllib.error.URLError, TimeoutError, OSError, RuntimeError, ValueError, KeyError, IndexError) as exc:
        if isinstance(exc, urllib.error.HTTPError):
            reason = f'HTTP {exc.code}' + ('，令牌无效或已撤销' if exc.code in (401, 403) else '')
        elif isinstance(exc, RuntimeError):
            reason = f'MCP 错误：{str(exc)[:200]}'
        else:
            reason = type(exc).__name__
        if throttled(state, 'unreachable_notified', now):
            return None, (f'Academic OS 不可达（{reason}）。请检查电脑是否开机、Academic OS 是否运行、'
                          'Tailscale 是否在线、令牌是否被撤销。')
        return None, None
    state.pop('unreachable_notified', None)
    if isinstance(payload, dict) and payload.get('error'):
        if throttled(state, 'error_notified', now):
            return None, f"Academic OS 返回错误：{payload['error']}（HTTP {payload.get('http_status')}），请检查令牌权限。"
        return None, None
    state.pop('error_notified', None)
    return payload, None


def decide_mail(url, token, state, consumer, now):
    page, problem = fetch(url, token, state, 'mail_feed', {'consumer': consumer, 'limit': 1, 'body_chars': 1}, now)
    if page is None:
        return bool(problem), problem
    reasons = []
    if page.get('items'):
        # Wake for newly arrived mail; an unchanged unacknowledged backlog (a run still working, or failing before
        # ack) is retried only every BACKLOG_RETRY_MINUTES so a broken agent does not burn tokens every tick.
        unread = page['high_water'] - page['cursor']
        fresh = page['high_water'] != state.get('woke_high_water')
        if fresh or now - state.get('woke_at', 0) >= BACKLOG_RETRY_MINUTES * 60:
            reasons.append(f'有新采集的邮件（未确认至少 {unread} 封）' if fresh else f'仍有 {unread} 封邮件未确认，重试处理')
            state.update(woke_high_water=page['high_water'], woke_at=now)
    announced = set(state.get('announced', []))
    current = set()
    for account in (page.get('health') or {}).get('authorizations', []):
        if account.get('state') in {'reauthorization_required', 'expiring'}:
            marker = f"{account['account_id']}:{account['state']}:{account.get('incident') or account.get('authorized_at')}"
            current.add(marker)
            if marker not in announced:
                label = account.get('email') or account['account_id']
                reasons.append(f'{label} 需要重新授权' if account['state'] == 'reauthorization_required'
                               else f"{label} 的 Google 授权预计 {account.get('expires_estimate')} 到期")
    state['announced'] = sorted(current)
    if reasons:
        reasons.append(f'请用 mail_feed(consumer="{consumer}") 读取并逐页 acknowledge_mail_feed')
    return bool(reasons), '；'.join(reasons) or None


def decide_brief(url, token, state, now):
    brief, problem = fetch(url, token, state, 'morning_brief', {}, now)
    if brief is None:
        return bool(problem), problem
    day = brief.get('date')
    if day and state.get('brief_date') == day:
        return False, None  # already delivered today; a second scheduler tick must not push it twice
    state['brief_date'] = day
    missed = brief.get('missed_checkins') or []
    # Overdue work not yet submitted is content; so is any health problem, including "no source connected".
    content = brief.get('today_blocks') or brief.get('due_72h') or brief.get('overdue') or missed \
        or brief.get('mail_pending') or (brief.get('health') not in (None, '正常'))
    if not content:
        return False, None
    parts = ['把下面的学业早报原样发给我：', brief.get('text', '')]
    if missed:
        blocks = [{'item_id': b['item_id'], 'start': b['start'], 'title': b.get('title', '')} for b in missed]
        parts.append('昨天这些学习块还没打卡，逐个问我做完没有；我回答后按我的原话调用 '
                     'study_block_checkin(item_id, start, done)，不要替我猜，我没回答的就不要记：'
                     + json.dumps(blocks, ensure_ascii=False))
    return True, '\n'.join(parts)


def decide(url, token, state, consumer='agent', mode='mail', now=None):
    now = time.time() if now is None else now
    if mode == 'brief':
        return decide_brief(url, token, state, now)
    return decide_mail(url, token, state, consumer, now)


def run_on_wake(command, context, token):
    # The agent's own launcher; the context travels in an environment variable, so no shell quoting is involved.
    env = {key: value for key, value in os.environ.items() if key != 'ACADEMIC_OS_TOKEN'}
    env['ACADEMIC_OS_WAKE_CONTEXT'] = context or ''
    done = subprocess.run(command, shell=True, env=env)
    if done.returncode:
        print(redact(f'warning: on-wake command exited with {done.returncode}', token), file=sys.stderr)


def check(url, token, consumer, config_path):
    """One health call, for setting up: prints a diagnosis, never wakes the agent."""
    try:
        health = call_tool(url, token, 'health', {})
        print(f"ok: Academic OS reachable, worker_online={health.get('worker_online')}, consumer={consumer}")
    except Exception as exc:  # noqa: BLE001 - diagnostic output only
        print(redact(f'fail: {type(exc).__name__}: {exc}', token))
    if config_path:
        print(f'config file: {config_path}; owner-only access: {permission_hint(config_path)}')


def main(argv=None):
    parser = argparse.ArgumentParser(description='Academic OS pre-run gate for a personal agent (never prints the token).')
    parser.add_argument('--config', help='JSON file with url, token and optionally consumer / on_wake')
    parser.add_argument('--consumer', help='mail_feed consumer name (default: config file, then "agent")')
    parser.add_argument('--mode', choices=['mail', 'brief'], default='mail')
    parser.add_argument('--state', help='State file (default: ~/.academic-os-agent/wake-<consumer>-<mode>.json)')
    parser.add_argument('--on-wake', help='Command to run when the agent should wake; gets ACADEMIC_OS_WAKE_CONTEXT')
    parser.add_argument('--check', action='store_true', help='Check the connection and config file permissions, then exit')
    args = parser.parse_args(argv)
    url, token, consumer, on_wake, config_path = settings(args.config, args.consumer)
    if args.check:
        check(url, token, consumer, config_path)
        return 0
    state_path = Path(args.state).expanduser() if args.state else agent_home() / f'wake-{consumer}-{args.mode}.json'
    state = load_state(state_path)
    wake, context = decide(url, token, state, consumer, args.mode)
    save_state(state_path, state)
    context = redact(context, token) if context else None
    command = args.on_wake or on_wake
    if wake and command:
        run_on_wake(command, context, token)
    # ASCII-escaped JSON: safe whatever console code page the scheduler runs the script under.
    print(json.dumps({'wakeAgent': wake, **({'context': context} if context else {})}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
