"""Tests for the agent layer itself: the interface every command relies on."""

import json
from datetime import datetime

import pytest

from ctools.agents import (
    AGENT_CLASSES, REGISTRY, Agent, ClaudeCodeAgent, ClaudeDesktopAgent,
    CodexAgent, GooseAgent, OpencodeAgent, PiAgent, SessionNotFound,
    UnsupportedOperation, epoch_ms, file_metadata, get_agent, normalize_name,
    parse_timestamp, scan_jsonl_head, text_of,
)


# --- Registry contract ---

def test_registry_keys_match_class_names():
    for name, agent in REGISTRY.items():
        assert agent.name == name
        assert isinstance(agent, Agent)


def test_registry_covers_every_agent_class():
    assert {cls.name for cls in AGENT_CLASSES} == set(REGISTRY)


def test_every_agent_implements_the_read_interface():
    """sessions() and messages() are the two methods with no default."""
    for cls in AGENT_CLASSES:
        assert cls.sessions is not Agent.sessions, f"{cls.__name__} cannot list sessions"
        assert cls.messages is not Agent.messages or cls.raw_messages is not Agent.raw_messages, \
            f"{cls.__name__} cannot read messages"


def test_every_agent_declares_a_default_path():
    for cls in AGENT_CLASSES:
        assert cls.default_base_path().is_absolute()


def test_agent_takes_an_explicit_base_path(tmp_path):
    agent = OpencodeAgent(tmp_path)
    assert agent.base_path == tmp_path
    assert agent.db_path == tmp_path / 'opencode.db'


def test_source_points_at_what_is_actually_read(tmp_path):
    assert ClaudeCodeAgent(tmp_path).source == tmp_path / 'projects/'
    assert OpencodeAgent(tmp_path).source == tmp_path / 'opencode.db'


def test_label_prefers_display_name():
    assert REGISTRY['claude-code'].label == 'Claude Code'


def test_registry_keys_are_shell_safe():
    """Keys are what users type as `cdir <agent>/`, so no quoting required."""
    for name in REGISTRY:
        assert name == normalize_name(name)
        assert ' ' not in name


def test_get_agent_accepts_display_name_spellings():
    for spelling in ('claude-code', 'Claude Code', 'CLAUDE_CODE', ' claude code '):
        assert get_agent(spelling) is REGISTRY['claude-code']


def test_get_agent_returns_none_for_unknown():
    assert get_agent('nonesuch') is None


# --- text_of ---

def test_text_of_plain_string():
    assert text_of("hello") == "hello"


def test_text_of_block_list():
    assert text_of([{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]) == "a\nb"


def test_text_of_skips_non_text_blocks():
    blocks = [{"type": "text", "text": "keep"},
              {"type": "tool_use", "id": "t1"},
              {"type": "thinking", "thinking": "drop"}]
    assert text_of(blocks) == "keep"


def test_text_of_codex_blocks():
    assert text_of([{"type": "input_text", "text": "in"},
                    {"type": "output_text", "text": "out"}]) == "in\nout"


def test_text_of_goose_legacy_blocks():
    assert text_of([{"Text": {"text": "legacy"}}]) == "legacy"


def test_text_of_single_block():
    assert text_of({"type": "text", "text": "solo"}) == "solo"


def test_text_of_nonsense():
    assert text_of(None) == ""
    assert text_of(42) == ""
    assert text_of([None, 7]) == ""


# --- Timestamps ---

def test_parse_timestamp_with_zulu():
    assert parse_timestamp("2026-01-02T03:04:05Z") is not None


def test_parse_timestamp_with_nanoseconds():
    """Goose writes nanosecond precision, which fromisoformat rejects."""
    assert parse_timestamp("2026-01-02T03:04:05.123456789Z") is not None


def test_parse_timestamp_returns_naive_local():
    assert parse_timestamp("2026-01-02T03:04:05Z").tzinfo is None


def test_parse_timestamp_rejects_junk():
    assert parse_timestamp("not a date") is None
    assert parse_timestamp(None) is None
    assert parse_timestamp("") is None


def test_epoch_ms():
    assert epoch_ms(1700000000000) == datetime.fromtimestamp(1700000000)
    assert epoch_ms(None) is None
    assert epoch_ms(0) is None


def test_file_metadata(tmp_path):
    path = tmp_path / 'f.txt'
    path.write_text('hello')
    ctime, mtime, size = file_metadata(path)
    assert size == 5
    assert isinstance(ctime, datetime) and isinstance(mtime, datetime)


# --- FileAgent lookup ---

def test_session_file_matches_on_stem(tmp_path):
    (tmp_path / 'projects').mkdir()
    target = tmp_path / 'projects' / 'ses_a.jsonl'
    target.write_text('')
    assert ClaudeCodeAgent(tmp_path).session_file('ses_a') == target


def test_missing_session_file_raises(tmp_path):
    with pytest.raises(SessionNotFound):
        ClaudeCodeAgent(tmp_path).messages('nope')


def test_session_not_found_names_agent_and_session(tmp_path):
    with pytest.raises(SessionNotFound) as excinfo:
        ClaudeCodeAgent(tmp_path).messages('ses_x')
    assert excinfo.value.agent == 'claude-code'
    assert excinfo.value.session_id == 'ses_x'


# --- JsonlAgent reading ---

def _claude_code_session(tmp_path, entries, session_id='ses_a'):
    project = tmp_path / 'projects' / 'proj'
    project.mkdir(parents=True)
    path = project / f'{session_id}.jsonl'
    path.write_text('\n'.join(json.dumps(e) for e in entries) + '\n')
    return path


def test_claude_code_reads_current_entry_types(tmp_path):
    """Current Claude Code writes type 'user'/'assistant' with block content."""
    _claude_code_session(tmp_path, [
        {"type": "mode", "mode": "normal"},
        {"type": "user", "message": {"role": "user", "content": "hello"}},
        {"type": "assistant", "message": {"role": "assistant",
                                          "content": [{"type": "text", "text": "hi"}]}},
    ])
    messages = ClaudeCodeAgent(tmp_path).messages('ses_a')
    assert [(m.role, m.content) for m in messages] == [('user', 'hello'), ('assistant', 'hi')]


def test_claude_code_reads_legacy_human_entries(tmp_path):
    _claude_code_session(tmp_path, [
        {"type": "human", "message": {"content": "old style"}},
    ])
    messages = ClaudeCodeAgent(tmp_path).messages('ses_a')
    assert [(m.role, m.content) for m in messages] == [('user', 'old style')]


def test_claude_code_session_name_from_ai_title(tmp_path):
    _claude_code_session(tmp_path, [
        {"type": "user", "message": {"role": "user", "content": "first prompt"}},
        {"type": "ai-title", "aiTitle": "A Good Title"},
    ])
    assert ClaudeCodeAgent(tmp_path).sessions()[0].name == 'A Good Title'


def test_claude_code_session_name_falls_back_to_first_prompt(tmp_path):
    _claude_code_session(tmp_path, [
        {"type": "user", "message": {"role": "user", "content": "first prompt"}},
    ])
    assert ClaudeCodeAgent(tmp_path).sessions()[0].name == 'first prompt'


def test_claude_code_records_model(tmp_path):
    _claude_code_session(tmp_path, [
        {"type": "assistant", "message": {"role": "assistant", "model": "claude-opus-5",
                                          "content": [{"type": "text", "text": "hi"}]}},
    ])
    assert ClaudeCodeAgent(tmp_path).sessions()[0].model == 'claude-opus-5'


def test_claude_code_create_session_seeds_source_cwd(tmp_path):
    """create_session(cwd=...) files the session under that cwd's project dir
    and records the cwd on every entry -- the source-cwd threading that makes
    `claude --resume` (run from that project dir) find a ccopy'd session.
    """
    from ctools.agents import Message
    agent = ClaudeCodeAgent(tmp_path)
    msgs = [Message(role='user', content='hi'),
            Message(role='assistant', content='hello')]
    new_id = agent.create_session(msgs, cwd='/home/u/proj')
    encoded = ''.join(c if c.isalnum() else '-' for c in '/home/u/proj')
    path = tmp_path / 'projects' / encoded / f'{new_id}.jsonl'
    assert path.exists(), f'expected the session at {path}'
    entries = [json.loads(line) for line in path.read_text().splitlines() if line]
    assert entries, 'no entries written'
    assert all(e.get('cwd') == '/home/u/proj' for e in entries if 'cwd' in e)


def test_claude_code_create_session_defaults_to_cwd(tmp_path, monkeypatch):
    """With no cwd, the session files under the invocation dir's project dir
    (the pre-existing behavior, kept as the fallback)."""
    import os
    from ctools.agents import Message
    monkeypatch.chdir(tmp_path)
    agent = ClaudeCodeAgent(tmp_path)
    new_id = agent.create_session([Message(role='user', content='hi')], cwd=None)
    files = list((tmp_path / 'projects').glob('*/' + f'{new_id}.jsonl'))
    assert len(files) == 1, f'expected one session file, found {files}'
    entry = json.loads(files[0].read_text().splitlines()[0])
    assert entry.get('cwd') == os.getcwd()


def test_claude_code_listing_only_scans_head(tmp_path):
    """Listing must not JSON-parse the whole transcript.

    The row metadata (cwd, title, first prompt, model) lives in the first few
    lines, so a multi-megabyte session must list as fast as a small one. We
    pin the behavior by asserting the message count is exact while the file is
    far larger than the head window.
    """
    project = tmp_path / 'projects' / 'proj'
    project.mkdir(parents=True)
    path = project / 'ses_big.jsonl'
    # Small head carrying all metadata...
    head = [
        {"type": "summary", "cwd": "/home/u/x"},
        {"type": "user", "message": {"role": "user", "content": "first prompt"}},
        {"type": "assistant", "message": {"role": "assistant",
                                          "model": "claude-opus-5",
                                          "content": [{"type": "text", "text": "hi"}]}},
        {"type": "ai-title", "aiTitle": "Big Session"},
    ]
    # ...then a large body of records that never carry metadata.
    body = [{"type": "assistant", "message": {"role": "assistant",
                                              "model": "claude-opus-5",
                                              "content": [{"type": "text",
                                                           "text": "x" * 2000}]}}
            for _ in range(400)]
    lines = [json.dumps(e) for e in head + body]
    path.write_text("\n".join(lines) + "\n")

    # Direct head scan: exact count, small parse set.
    entries, count = scan_jsonl_head(path, max_bytes=65536)
    assert count == len(head) + len(body)
    assert len(entries) < len(head) + len(body)  # did not parse the whole body

    # End-to-end: the row is correct and complete.
    s = ClaudeCodeAgent(tmp_path).sessions()[0]
    assert s.name == 'Big Session'
    assert s.path == '/home/u/x'
    assert s.model == 'claude-opus-5'
    assert s.message_count == len(head) + len(body)


def test_scan_jsonl_head_counts_unterminated_final_record(tmp_path):
    p = tmp_path / 'a.jsonl'
    # No trailing newline: the last record still counts.
    p.write_text(json.dumps({"type": "user", "message": {"content": "a"}}) + "\n"
                 + json.dumps({"type": "user", "message": {"content": "b"}}))
    entries, count = scan_jsonl_head(p)
    assert count == 2
    assert len(entries) == 2


def test_scan_jsonl_head_empty_file(tmp_path):
    p = tmp_path / 'a.jsonl'
    p.write_text("")
    assert scan_jsonl_head(p) == ([], 0)


def test_lines_are_derived_from_messages(tmp_path):
    _claude_code_session(tmp_path, [
        {"type": "user", "message": {"role": "user", "content": "one\n\ntwo"}},
    ])
    assert ClaudeCodeAgent(tmp_path).lines('ses_a') == [
        (1, 'user: one'), (2, 'user: two')]


def test_raw_messages_keeps_system_turns(tmp_path):
    _claude_code_session(tmp_path, [
        {"type": "system", "message": {"role": "system", "content": "be brief"}},
        {"type": "user", "message": {"role": "user", "content": "hi"}},
    ])
    agent = ClaudeCodeAgent(tmp_path)
    assert [m.role for m in agent.raw_messages('ses_a')] == ['system', 'user']
    assert [m.role for m in agent.messages('ses_a')] == ['user']


# --- JsonlAgent writing ---

def test_inject_system_prepends_when_absent(tmp_path):
    path = _claude_code_session(tmp_path, [
        {"type": "user", "message": {"role": "user", "content": "hi"}},
    ])
    ClaudeCodeAgent(tmp_path).inject_system('ses_a', 'be brief')
    first = json.loads(path.read_text().splitlines()[0])
    assert first['message']['content'] == 'be brief'


def test_inject_system_replaces_when_present(tmp_path):
    path = _claude_code_session(tmp_path, [
        {"type": "system", "message": {"role": "system", "content": "old"}},
        {"type": "user", "message": {"role": "user", "content": "hi"}},
    ])
    ClaudeCodeAgent(tmp_path).inject_system('ses_a', 'new')
    lines = path.read_text().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])['message']['content'] == 'new'


def test_inject_toolcall_appends_and_then_replaces(tmp_path):
    path = _claude_code_session(tmp_path, [
        {"type": "user", "message": {"role": "user", "content": "hi"}},
    ])
    agent = ClaudeCodeAgent(tmp_path)
    agent.inject_toolcall('ses_a', 'first', tool_name='ctx')
    agent.inject_toolcall('ses_a', 'second', tool_name='ctx')
    lines = path.read_text().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[-1])['content'] == 'second'


def test_remove_messages_counts_messages_not_lines(tmp_path):
    """Indices come from raw_messages, so bookkeeping lines must not shift them."""
    path = _claude_code_session(tmp_path, [
        {"type": "mode", "mode": "normal"},
        {"type": "user", "message": {"role": "user", "content": "keep me"}},
        {"type": "permission-mode", "permissionMode": "auto"},
        {"type": "assistant", "message": {"role": "assistant", "content": "drop me"}},
    ])
    removed = ClaudeCodeAgent(tmp_path).remove_messages('ses_a', [1])
    assert removed == 1
    remaining = [json.loads(l) for l in path.read_text().splitlines()]
    assert [e['type'] for e in remaining] == ['mode', 'user', 'permission-mode']


# --- JsonAgent ---

def _claude_desktop_session(tmp_path, data, session_id='ses_a'):
    d = tmp_path / 'local-agent-mode-sessions'
    d.mkdir(parents=True)
    path = d / f'{session_id}.json'
    path.write_text(json.dumps(data))
    return path


def test_claude_desktop_reads_message_list(tmp_path):
    _claude_desktop_session(tmp_path, [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ])
    messages = ClaudeDesktopAgent(tmp_path).messages('ses_a')
    assert [(m.role, m.content) for m in messages] == [('user', 'hi'), ('assistant', 'hello')]


def test_claude_desktop_reads_wrapped_messages(tmp_path):
    _claude_desktop_session(tmp_path, {"name": "Chat", "messages": [
        {"role": "user", "content": "hi"}]})
    assert ClaudeDesktopAgent(tmp_path).sessions()[0].name == 'Chat'


def test_claude_desktop_skips_config_files(tmp_path):
    _claude_desktop_session(tmp_path, [{"role": "user", "content": "hi"}])
    (tmp_path / 'local-agent-mode-sessions' / 'manifest.json').write_text('{}')
    sessions = ClaudeDesktopAgent(tmp_path).sessions()
    assert [s.id for s in sessions] == ['ses_a']


def test_claude_desktop_ignores_nested_plugin_data(tmp_path):
    # hal.local: plugin/skill data nested under local-agent-mode-sessions/
    # (skills-plugin/..., .claude-plugin/..., <uuid>/<uuid>/...) is not a
    # conversation, even though it is a .json file the recursive glob matches.
    _claude_desktop_session(tmp_path, [{"role": "user", "content": "hi"}])
    plugin = tmp_path / 'local-agent-mode-sessions' / 'skills-plugin' / 'ab37' / 'f1be'
    (plugin / '.claude-plugin').mkdir(parents=True)
    (plugin / '.claude-plugin' / 'plugin.json').write_text('{}')
    (plugin / 'manifest.json').write_text('{}')
    skill = plugin / 'skills' / 'iphone-widget-builder'
    (skill / 'profiles').mkdir(parents=True)
    (skill / 'profiles' / 'ios-27.0.json').write_text('{}')
    (skill / 'icons.json').write_text('{}')
    (skill / 'config.json').write_text('{}')
    nested = tmp_path / 'local-agent-mode-sessions' / 'ses_b' / 'ab37'
    nested.mkdir(parents=True)
    (nested / 'scheduled-tasks.json').write_text('{}')
    (nested / 'rpm').mkdir()
    (nested / 'rpm' / 'manifest.json').write_text('{}')
    sessions = ClaudeDesktopAgent(tmp_path).sessions()
    assert [s.id for s in sessions] == ['ses_a']


def test_json_inject_system_round_trips(tmp_path):
    path = _claude_desktop_session(tmp_path, [{"role": "user", "content": "hi"}])
    ClaudeDesktopAgent(tmp_path).inject_system('ses_a', 'be brief')
    data = json.loads(path.read_text())
    assert data[0] == {"role": "system", "content": "be brief"}

    ClaudeDesktopAgent(tmp_path).inject_system('ses_a', 'be briefer')
    data = json.loads(path.read_text())
    assert len(data) == 2
    assert data[0]['content'] == 'be briefer'


def test_json_remove_messages(tmp_path):
    path = _claude_desktop_session(tmp_path, [
        {"role": "user", "content": "one"},
        {"role": "assistant", "content": "two"},
    ])
    assert ClaudeDesktopAgent(tmp_path).remove_messages('ses_a', [0]) == 1
    assert json.loads(path.read_text()) == [{"role": "assistant", "content": "two"}]


# --- Codex ---

def _codex_rollout(tmp_path, entries, name='rollout-2026-01-01T00-00-00-abc123.jsonl'):
    d = tmp_path / 'sessions' / '2026' / '01'
    d.mkdir(parents=True)
    path = d / name
    path.write_text('\n'.join(json.dumps(e) for e in entries) + '\n')
    return path


def test_codex_sessions_from_rollout_header(tmp_path):
    _codex_rollout(tmp_path, [
        {"session_meta": {"id": "abc123", "title": "Fix the parser"}},
        {"type": "response_item", "payload": {"type": "message", "role": "user",
                                              "content": [{"type": "input_text", "text": "go"}]}},
    ])
    sessions = CodexAgent(tmp_path).sessions()
    assert [(s.id, s.name) for s in sessions] == [('abc123', 'Fix the parser')]


def test_codex_reads_rollout_messages(tmp_path):
    """Codex had no reader at all before the agent layer; it does now."""
    _codex_rollout(tmp_path, [
        {"session_meta": {"id": "abc123"}},
        {"type": "response_item", "payload": {"type": "message", "role": "user",
                                              "content": [{"type": "input_text", "text": "go"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                              "content": [{"type": "output_text", "text": "done"}]}},
        {"type": "event_msg", "payload": {"type": "token_count"}},
    ])
    messages = CodexAgent(tmp_path).messages('abc123')
    assert [(m.role, m.content) for m in messages] == [('user', 'go'), ('assistant', 'done')]


def test_codex_finds_session_by_uuid_in_filename(tmp_path):
    _codex_rollout(tmp_path, [{"session_meta": {"id": "abc123"}}])
    assert CodexAgent(tmp_path).session_file('abc123') is not None


# --- Pi refuses what it cannot do safely ---

@pytest.mark.parametrize('operation', ['inject_system', 'inject_toolcall', 'remove_messages'])
def test_pi_refuses_mutation(tmp_path, operation):
    agent = PiAgent(tmp_path)
    arg = [] if operation == 'remove_messages' else 'text'
    with pytest.raises(UnsupportedOperation):
        getattr(agent, operation)('ses_a', arg)


def test_unsupported_operation_names_the_agent(tmp_path):
    with pytest.raises(UnsupportedOperation) as excinfo:
        PiAgent(tmp_path).inject_system('ses_a', 'x')
    assert 'pi' in str(excinfo.value)


def test_goose_refuses_injection_rather_than_writing_the_wrong_db(tmp_path):
    """Goose is 'sqlite' like opencode but shares none of its schema."""
    with pytest.raises(UnsupportedOperation):
        GooseAgent(tmp_path).inject_system('ses_a', 'x')


# --- token_usage ---

def test_token_usage_defaults_to_none(tmp_path):
    assert ClaudeCodeAgent(tmp_path).token_usage('ses_a') is None


# --- role canonicalisation (cgrep --role) ---

def test_canonical_role_folds_variants():
    assert Agent._canonical_role('toolResult') == 'tool'
    assert Agent._canonical_role('tool_result') == 'tool'
    assert Agent._canonical_role('human') == 'user'
    assert Agent._canonical_role('assistant') == 'assistant'
    assert Agent._canonical_role('system') == 'system'
    # an unknown role is returned unchanged so it still shows / can be filtered
    assert Agent._canonical_role('weirdrole') == 'weirdrole'
    assert Agent._canonical_role('') == ''


def test_lines_with_role_canonicalises_role_names(tmp_path):
    """The base stream folds an agent's variant role name to its canonical one,
    so a single --tool filter works even for agents that store tool output
    under a name like pi's ``toolResult``."""
    from ctools.agents import Message
    agent = object.__new__(Agent)
    agent.raw_messages = lambda _sid: [
        Message(role='user', content='hi'),
        Message(role='toolResult', content='df output'),
        Message(role='system', content='sys'),
    ]
    lines = agent.lines_with_role('s')
    assert {role for _, _, role in lines} == {'user', 'tool', 'system'}
    # the line text carries the canonical role, not the raw one
    assert any(line.startswith('tool: df output') for _, line, _ in lines)


# --- Claude Code: tool calls/results live in content blocks, not roles ---

def test_claude_code_lines_with_role_surfaces_tool_and_system(tmp_path):
    """Claude Code keeps tool_use / tool_result as content blocks (not
    role-tagged messages), so the base stream never exposes them.  The
    override re-walks the JSONL and surfaces them under the ``tool`` role,
    plus ``system`` entries, so ``cgrep --tool`` / ``--system`` work."""
    sid = 'cc-lwr-1'
    entries = [
        {'type': 'system', 'message': {'role': 'system',
                                       'content': 'You are Claude.'}},
        {'type': 'user', 'message': {'role': 'user', 'content': 'user hello'}},
        {'type': 'assistant', 'message': {'role': 'assistant', 'content': [
            {'type': 'text', 'text': 'let me run it'},
            {'type': 'tool_use', 'id': 't1', 'name': 'Bash',
             'input': {'command': 'ls -la'}},
        ]}},
        {'type': 'user', 'message': {'role': 'user', 'content': [
            {'type': 'tool_result', 'tool_use_id': 't1',
             'content': 'total 5\nfile-a'},
        ]}},
        {'type': 'assistant', 'message': {'role': 'assistant',
                                          'content': 'assistant done'}},
    ]
    proj = tmp_path / 'projects' / '-tmp'
    proj.mkdir(parents=True, exist_ok=True)
    (proj / f'{sid}.jsonl').write_text(
        '\n'.join(json.dumps(e) for e in entries) + '\n')

    lines = ClaudeCodeAgent(tmp_path).lines_with_role(sid)
    roles = {role for _, _, role in lines}
    assert roles == {'user', 'assistant', 'system', 'tool'}
    text = '\n'.join(line for _, line, _ in lines)
    # the tool call, the tool result, and the system prompt are all reachable
    assert 'Bash' in text and 'ls -la' in text
    assert 'total 5' in text and 'file-a' in text
    assert 'You are Claude.' in text
    # tool_result must NOT also leak in as a plain user conversation line
    assert not any(role == 'user' and 'total 5' in line
                   for _, line, role in lines)


def test_claude_code_subagent_sessions_carry_parent_id(tmp_path):
    """Subagent transcripts (stored under <parent>/subagents/) are classified
    under their parent session."""
    project = tmp_path / 'projects' / 'proj'
    sub = project / 'ses_parent' / 'subagents'
    sub.mkdir(parents=True)
    (project / 'ses_parent.jsonl').write_text(
        json.dumps({"type": "user",
                    "message": {"role": "user", "content": "main task"}}) + '\n')
    (sub / 'agent-abc123.jsonl').write_text(
        json.dumps({"type": "user", "sessionId": "ses_parent",
                    "message": {"role": "user", "content": "subagent task"}}) + '\n')
    sessions = {s.id: s for s in ClaudeCodeAgent(tmp_path).sessions()}
    assert sessions['agent-abc123'].parent_id == 'ses_parent'
    assert sessions['ses_parent'].parent_id is None


def test_claude_code_subagent_parent_falls_back_to_directory(tmp_path):
    """When the first entry has no sessionId, the directory name is the
    parent."""
    project = tmp_path / 'projects' / 'proj'
    sub = project / 'ses_parent' / 'subagents'
    sub.mkdir(parents=True)
    (sub / 'agent-abc123.jsonl').write_text(
        json.dumps({"type": "user",
                    "message": {"role": "user", "content": "subagent task"}}) + '\n')
    sessions = {s.id: s for s in ClaudeCodeAgent(tmp_path).sessions()}
    assert sessions['agent-abc123'].parent_id == 'ses_parent'
