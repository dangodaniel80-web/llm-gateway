import check_secrets as cs

# Fake values are assembled at run time so this file never contains a key-shaped string.
FAKE_KEY = "sk-" + "or-v1-" + "a1b2" * 16
FAKE_TOKEN = "Xy7" * 14  # not hex, so it exercises the random-token rule
NAME = "CF_AIG_TOKEN"


def rules(text):
    return {name for _, name in cs.scan_text(text)}


def test_openrouter_key_flagged():
    assert "openrouter-key" in rules(f"key = {FAKE_KEY}")


def test_bearer_flagged_but_placeholder_is_not():
    assert "bearer-token" in rules("Authorization: Bearer " + FAKE_TOKEN)
    assert rules("Authorization: Bearer <LITELLM_MASTER_KEY>") == set()


def test_env_assignment_needs_a_value():
    assert "env-assignment" in rules(f"{NAME}=abc")
    assert "env-assignment" in rules(f'$env:{NAME} = "abc"')
    assert rules(f"{NAME}=") == set()
    assert rules(f"{NAME}=               # setup scripts only") == set()
    assert rules(f"{NAME}=<placeholder>") == set()


def test_random_token_flagged_but_identifiers_are_not():
    assert "random-token" in rules(f"x: {FAKE_TOKEN}")
    assert rules("async_post_call_response_headers_hook") == set()
    assert rules("UPSTREAM_DAILY_CAP and BREAKER_S") == set()


def test_hex_flagged_unless_it_is_a_commit_or_hash():
    sha = "0123456789abcdef" * 3
    assert "hex-token" in rules(f"secret {sha}")
    assert rules(f'"git_commit": "{sha}"') == set()
    assert rules(f"config sha256 {sha}") == set()


def test_forbidden_paths():
    assert cs.forbidden(".env") == "env-file"
    assert cs.forbidden(".env.local") == "env-file"
    assert cs.forbidden("data/real.db") == "forbidden-folder"
    assert cs.forbidden("x/y.db") == "database-file"
    assert cs.forbidden(".env.example") is None
    assert cs.forbidden("results/r1/summary.json") is None


def test_check_files_reports_path_line_and_never_the_value(tmp_path):
    (tmp_path / "bad.txt").write_text(f"ok\nkey = {FAKE_KEY}\n", encoding="utf-8")
    (tmp_path / "good.txt").write_text("nothing here\n", encoding="utf-8")
    (tmp_path / "blob.bin").write_bytes(b"\xff\xfe\x00" + FAKE_KEY.encode())
    problems = cs.check_files(tmp_path, ["bad.txt", "good.txt", "blob.bin", "gone.txt"])
    assert problems == ["bad.txt:2: openrouter-key"]
    assert FAKE_KEY not in "".join(problems)


# Telegram (Milestone 10). Assembled at run time so this file holds no token-, chat-id- or assignment-shaped string.
FAKE_TG = "1234567" + "890:" + "AAH" + "x7Q" * 11  # digits, a colon, 35 token characters
TG_TOKEN, TG_CHAT = "TELEGRAM_" + "BOT_TOKEN", "TELEGRAM_" + "CHAT_ID"


def test_telegram_bot_token_flagged():
    assert "telegram-bot-token" in rules(f"token {FAKE_TG}")
    assert rules("1234567890:AAH...") == set()  # the shape example in telegram_setup.ps1


def test_telegram_names_are_secret_assignments():
    assert "env-assignment" in rules(f"{TG_TOKEN}=abc")
    assert "env-assignment" in rules(f"{TG_CHAT}=" + "123456789")
    assert rules(f"{TG_TOKEN}=") == set()


def test_numeric_chat_id_in_a_config_is_flagged():
    assert "telegram-chat-id" in rules("        chat_" + "id: 123456789")
    assert rules("chat_id_file: ../runtime/telegram_chat_id") == set()


def test_monitoring_runtime_and_tools_can_never_be_committed():
    assert cs.forbidden("tools/prometheus/prometheus.exe") == "forbidden-folder"
    assert cs.forbidden("monitoring/runtime/telegram_bot_token") == "forbidden-folder"
    assert cs.forbidden("monitoring/exporter.py") is None


def test_a_variable_reference_is_not_a_secret_value():
    assert rules(f'$newLine = "{TG_CHAT}=$chatId"') == set()
    assert rules(f"{TG_TOKEN}=${{TOKEN}}") == set()
    assert "env-assignment" in rules(f"{TG_TOKEN}=a$b")  # a literal that merely contains a $ is still a value
