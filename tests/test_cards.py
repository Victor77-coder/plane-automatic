import json

import click.testing
import httpx
import pytest

from plane_cli.cards import (
    CardError,
    filter_work_items,
    person_from,
    public_name,
    resolve_state,
)
from plane_cli.cli import cli
from plane_cli.client import PlaneClient
from plane_cli.html import markdown_to_html

CG_ID = "11111111-1111-4111-8111-111111111111"
SUP_ID = "22222222-2222-4222-8222-222222222222"
ITEM_ID = "33333333-3333-4333-8333-333333333333"
OTHER_ID = "44444444-4444-4444-8444-444444444444"
PROGRESS_ITEM_ID = "55555555-5555-4555-8555-555555555555"
SUP_ITEM_ID = "66666666-6666-4666-8666-666666666666"
SUP_OTHER_ID = "77777777-7777-4777-8777-777777777777"
TODO_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"
PROGRESS_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2"
REVIEW_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3"
QA_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa4"
BACK_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1"
API_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2"
SUP_TODO_ID = "cccccccc-cccc-4ccc-8ccc-ccccccccccc1"
CG_LABEL_ID = "dddddddd-dddd-4ddd-8ddd-ddddddddddd1"
OUTRO_ID = "dddddddd-dddd-4ddd-8ddd-ddddddddddd2"
USER_ID = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
COMMENT_NEW = "ffffffff-ffff-4fff-8fff-fffffffffff1"
COMMENT_OLD = "ffffffff-ffff-4fff-8fff-fffffffffff2"
CREATED_COMMENT = "ffffffff-ffff-4fff-8fff-fffffffffff3"

PREFIX = "/api/v1/workspaces/acme"
TOKEN = "plane_api_test"
EMAIL = "ana@example.com"

CG_PROJECT = {"id": CG_ID, "identifier": "CONTROLGOV", "name": "Controlegov"}
SUP_PROJECT = {"id": SUP_ID, "identifier": "SUPORTE", "name": "Suporte"}

CG_STATES = [
    {"id": TODO_ID, "name": "Todo", "group": "unstarted", "sequence": 1},
    {"id": PROGRESS_ID, "name": "In Progress", "group": "started", "sequence": 2},
    {"id": REVIEW_ID, "name": "In Review", "group": "started", "sequence": 3},
    {"id": QA_ID, "name": "QA", "group": "started", "sequence": 4},
]
SUP_STATES = [
    {"id": SUP_TODO_ID, "name": "Todo", "group": "unstarted", "sequence": 1},
]
CG_LABELS = [
    {"id": BACK_ID, "name": "back"},
    {"id": API_ID, "name": "api"},
]
SUP_LABELS = [
    {"id": CG_LABEL_ID, "name": "Controlegov"},
    {"id": OUTRO_ID, "name": "outro"},
]

DETAIL = {
    "id": ITEM_ID,
    "name": "Ajustar filtro de contratos",
    "sequence_id": 142,
    "priority": "high",
    "project": CG_ID,
    "state": {"id": TODO_ID, "name": "Todo", "group": "unstarted"},
    "labels": [{"id": BACK_ID, "name": "back"}],
    "assignees": [
        {
            "id": USER_ID,
            "display_name": "Ana Lima",
            "email": EMAIL,
        }
    ],
    "description_html": "<p>O filtro ignora contratos vencidos.</p>",
}
SUP_DETAIL = {
    "id": SUP_ITEM_ID,
    "name": "Cliente sem acesso",
    "sequence_id": 1645,
    "priority": "medium",
    "project": SUP_ID,
    "state": {"id": SUP_TODO_ID, "name": "Todo", "group": "unstarted"},
    "labels": [{"id": CG_LABEL_ID, "name": "Controlegov"}],
    "assignees": [],
    "description_html": "<p>Relato.</p>",
}
CG_LIST = [
    {
        "id": ITEM_ID,
        "name": "Ajustar filtro de contratos",
        "sequence_id": 142,
        "priority": "high",
        "state": TODO_ID,
        "labels": [BACK_ID],
        "assignees": [USER_ID],
    },
    {
        "id": OTHER_ID,
        "name": "Todo sem a label",
        "sequence_id": 10,
        "priority": "low",
        "state": TODO_ID,
        "labels": [API_ID],
        "assignees": [],
    },
    {
        "id": PROGRESS_ITEM_ID,
        "name": "Já em progresso",
        "sequence_id": 200,
        "priority": "medium",
        "state": PROGRESS_ID,
        "labels": [BACK_ID],
        "assignees": [],
    },
]
SUP_LIST = [
    {
        "id": SUP_ITEM_ID,
        "name": "Cliente sem acesso",
        "sequence_id": 1645,
        "priority": "medium",
        "state": SUP_TODO_ID,
        "labels": [CG_LABEL_ID],
        "assignees": [],
    },
    {
        "id": SUP_OTHER_ID,
        "name": "Outro produto",
        "sequence_id": 8,
        "priority": "none",
        "state": SUP_TODO_ID,
        "labels": [OUTRO_ID],
        "assignees": [],
    },
]
COMMENTS = [
    {
        "id": COMMENT_NEW,
        "comment_html": "<p>Resposta nova.</p>",
        "created_at": "2026-03-01T12:00:00Z",
        "actor": {"id": USER_ID, "display_name": "Ana Lima", "email": EMAIL},
    },
    {
        "id": COMMENT_OLD,
        "comment_html": "<p>Primeiro comentário.</p>",
        "created_at": "2026-01-15T12:00:00Z",
        "actor": {"id": USER_ID, "display_name": "Ana Lima", "email": EMAIL},
    },
]


def _page(rows: list) -> httpx.Response:
    return httpx.Response(200, json={"results": rows, "next_page_results": False})


def _json(payload: dict, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=payload)


class FakePlane:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.writes: list[tuple[str, str, dict | None]] = []
        self.api_keys: set[str] = set()

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        header = request.headers.get("x-api-key")
        if header:
            self.api_keys.add(header)
        if request.method in {"POST", "PATCH"}:
            raw = request.content.decode() if request.content else ""
            self.writes.append(
                (request.method, request.url.path, json.loads(raw) if raw else None)
            )
        return self._route(request.method, request.url.path, request)

    def _route(self, method: str, path: str, request: httpx.Request) -> httpx.Response:
        if path == f"{PREFIX}/projects/" and method == "GET":
            return _page([CG_PROJECT, SUP_PROJECT])
        if path == f"{PREFIX}/projects/{CG_ID}/" and method == "GET":
            return _json(CG_PROJECT)
        if path == f"{PREFIX}/projects/{SUP_ID}/" and method == "GET":
            return _json(SUP_PROJECT)
        if path == f"{PREFIX}/projects/{CG_ID}/states/" and method == "GET":
            return _page(CG_STATES)
        if path == f"{PREFIX}/projects/{SUP_ID}/states/" and method == "GET":
            return _page(SUP_STATES)
        if path == f"{PREFIX}/projects/{CG_ID}/labels/" and method == "GET":
            return _page(CG_LABELS)
        if path == f"{PREFIX}/projects/{SUP_ID}/labels/" and method == "GET":
            return _page(SUP_LABELS)
        if path.endswith("/comments/") and method == "GET":
            if ITEM_ID in path:
                return _page(COMMENTS)
            return _page([])
        if path.endswith("/comments/") and method == "POST":
            body = json.loads(request.content.decode())
            return _json(
                {"id": CREATED_COMMENT, "comment_html": body.get("comment_html")},
                status=201,
            )
        if path == f"{PREFIX}/projects/{CG_ID}/work-items/{ITEM_ID}/" and method == "GET":
            return _json(DETAIL)
        if path == f"{PREFIX}/projects/{CG_ID}/work-items/{ITEM_ID}/" and method == "PATCH":
            body = json.loads(request.content.decode())
            return _json({**DETAIL, "state": body.get("state")})
        if path == f"{PREFIX}/projects/{SUP_ID}/work-items/{SUP_ITEM_ID}/" and method == "GET":
            return _json(SUP_DETAIL)
        if path == f"{PREFIX}/projects/{CG_ID}/work-items/" and method == "GET":
            return self._collection(CG_LIST, request)
        if path == f"{PREFIX}/projects/{SUP_ID}/work-items/" and method == "GET":
            return self._collection(SUP_LIST, request)
        if path == f"{PREFIX}/work-items/CONTROLGOV-142/" and method == "GET":
            return _json(DETAIL)
        if path == f"{PREFIX}/work-items/SUPORTE-1645/" and method == "GET":
            return _json(SUP_DETAIL)
        return httpx.Response(404, json={"detail": path})

    @staticmethod
    def _collection(rows: list[dict], request: httpx.Request) -> httpx.Response:
        if "sequence_id" in request.url.params:
            sequence = int(request.url.params["sequence_id"])
            return _page([row for row in rows if int(row["sequence_id"]) == sequence])
        return _page(rows)


def invoke(args: list[str]) -> click.testing.Result:
    try:
        runner = click.testing.CliRunner(mix_stderr=False)
    except TypeError:
        runner = click.testing.CliRunner()
    return runner.invoke(cli, args)


def outs(result: click.testing.Result) -> tuple[str, str]:
    return result.stdout or "", result.stderr or ""


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path):
    (tmp_path / ".env").write_text(
        "\n".join(
            [
                f"PLANE_API_KEY={TOKEN}",
                "PLANE_BASE_URL=https://plane.example",
                "PLANE_WORKSPACE_SLUG=acme",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    return tmp_path


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> FakePlane:
    plane = FakePlane()
    real = httpx.Client

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(plane.handler)
        return real(*args, **kwargs)

    monkeypatch.setattr("plane_cli.client.httpx.Client", factory)
    return plane


def test_markdown_to_html_escapa_e_formata() -> None:
    rendered = markdown_to_html("Linha um.\n\nLinha dois.")
    assert rendered == "<p>Linha um.</p><p>Linha dois.</p>"
    bold = markdown_to_html("**negrito** e *italico*")
    assert "<strong>negrito</strong>" in bold
    assert "<em>italico</em>" in bold
    assert "<script>" not in markdown_to_html("alerta <script>alert(1)</script>")
    assert "alert(1)" in markdown_to_html("alerta <script>alert(1)</script>")
    assert markdown_to_html("- um\n- dois") == "<ul><li>um</li><li>dois</li></ul>"
    fenced = markdown_to_html("```\nprint(1)\n```")
    assert fenced == "<pre><code>print(1)</code></pre>"
    link = markdown_to_html("[doc](https://example.com/a)")
    assert 'href="https://example.com/a"' in link
    unsafe = markdown_to_html("[x](javascript:alert(1))")
    assert 'href="javascript:' not in unsafe


def test_resolve_state_case_insensitive_and_invalid() -> None:
    assert resolve_state(CG_STATES, "in progress")["id"] == PROGRESS_ID
    assert resolve_state(CG_STATES, "qa")["name"] == "QA"
    try:
        resolve_state(CG_STATES, "Fechado")
    except CardError as exc:
        message = str(exc)
    else:
        raise AssertionError("esperava CardError")
    assert "Fechado" in message
    assert "Estados válidos:" in message
    for name in ("Todo", "In Progress", "In Review", "QA"):
        assert name in message

    duplicated = [
        {"id": TODO_ID, "name": "QA", "group": "started", "sequence": 1},
        {"id": PROGRESS_ID, "name": "qa", "group": "unstarted", "sequence": 2},
    ]
    try:
        resolve_state(duplicated, "Qa")
    except CardError as exc:
        assert "mais de um estado" in str(exc)
    else:
        raise AssertionError("esperava estado ambíguo")


def test_public_name_omits_email() -> None:
    assert public_name({"display_name": "Ana Lima", "email": EMAIL}) == "Ana Lima"
    assert public_name({"display_name": EMAIL, "first_name": "Ana"}) == "Ana"
    assert public_name({"email": EMAIL}) == ""
    assert person_from({"id": USER_ID, "display_name": "Ana Lima", "email": EMAIL}) == {
        "id": USER_ID,
        "name": "Ana Lima",
    }


def test_filter_requires_every_label_and_state() -> None:
    labels = [{"id": BACK_ID, "name": "back"}, {"id": API_ID, "name": "api"}]
    both = {"id": "1", "state": TODO_ID, "labels": [BACK_ID, API_ID]}
    only_back = {"id": "2", "state": TODO_ID, "labels": [BACK_ID]}
    other_state = {"id": "3", "state": PROGRESS_ID, "labels": [BACK_ID, API_ID]}
    matched = filter_work_items(
        [both, only_back, other_state],
        state=CG_STATES[0],
        label_ids=[BACK_ID, API_ID],
        label_names=["back", "api"],
        project_labels=labels,
        states=CG_STATES,
    )
    assert [item["id"] for item in matched] == ["1"]


def test_existing_commands_remain() -> None:
    names = set(cli.list_commands(None))
    assert {"projects", "labels", "states", "intake", "suporte", "tecnica", "card"} <= names
    card = cli.commands["card"]
    assert {"ver", "listar", "comentar", "estado"} <= set(card.list_commands(None))
    result = invoke(["card", "--help"])
    stdout, _stderr = outs(result)
    assert result.exit_code == 0
    assert "ver" in stdout
    assert "listar" in stdout


def test_ver_por_chave(env, api: FakePlane) -> None:
    result = invoke(["card", "ver", "CONTROLGOV-142"])
    stdout, stderr = outs(result)
    assert result.exit_code == 0, (stdout, stderr, result.exception)
    payload = json.loads(stdout)
    assert payload["key"] == "CONTROLGOV-142"
    assert payload["name"] == "Ajustar filtro de contratos"
    assert payload["state"] == "Todo"
    assert payload["labels"] == ["back"]
    assert payload["assignees"] == [{"id": USER_ID, "name": "Ana Lima"}]
    assert payload["description"] == "O filtro ignora contratos vencidos."
    assert [comment["text"] for comment in payload["comments"]] == [
        "Primeiro comentário.",
        "Resposta nova.",
    ]
    assert payload["comments"][0]["id"] == COMMENT_OLD
    assert payload["comments"][0]["url"].endswith(f"#comment-{COMMENT_OLD}")
    assert "CONTROLGOV-142" in payload["url"]
    assert EMAIL not in stdout
    assert EMAIL not in stderr
    assert TOKEN not in stdout
    assert TOKEN not in stderr
    assert TOKEN in api.api_keys
    assert not any(method == "POST" for method, _path in api.calls)
    assert not any(method == "PATCH" for method, _path in api.calls)


def test_ver_por_uuid(env, api: FakePlane) -> None:
    result = invoke(["card", "ver", ITEM_ID, "--projeto", "CONTROLGOV"])
    stdout, stderr = outs(result)
    assert result.exit_code == 0, (stdout, stderr, result.exception)
    payload = json.loads(stdout)
    assert payload["id"] == ITEM_ID
    assert payload["key"] == "CONTROLGOV-142"


def test_ver_uuid_sem_projeto_varre_os_boards(env, api: FakePlane) -> None:
    result = invoke(["card", "ver", SUP_ITEM_ID])
    stdout, stderr = outs(result)
    assert result.exit_code == 0, (stdout, stderr, result.exception)
    payload = json.loads(stdout)
    assert payload["key"] == "SUPORTE-1645"
    assert payload["name"] == "Cliente sem acesso"
    assert payload["description"] == "Relato."
    missing = invoke(["card", "ver", "00000000-0000-4000-8000-000000000099"])
    _stdout, stderr = outs(missing)
    assert missing.exit_code != 0
    assert "não encontrado" in stderr


def test_ver_card_nao_encontrado(env, api: FakePlane) -> None:
    result = invoke(["card", "ver", "CONTROLGOV-999"])
    stdout, stderr = outs(result)
    assert result.exit_code != 0
    assert "não encontrado" in stderr
    assert TOKEN not in stderr
    assert TOKEN not in stdout
    assert not api.writes


def test_ver_identificador_invalido(env, api: FakePlane) -> None:
    result = invoke(["card", "ver", "sem-chave"])
    _stdout, stderr = outs(result)
    assert result.exit_code != 0
    assert "Identificador inválido" in stderr
    assert api.calls == []


def test_listar_estado_e_label(env, api: FakePlane) -> None:
    result = invoke(
        ["card", "listar", "CONTROLGOV", "--estado", "todo", "--label", "BACK"]
    )
    stdout, stderr = outs(result)
    assert result.exit_code == 0, (stdout, stderr, result.exception)
    payload = json.loads(stdout)
    assert payload["count"] == 1
    assert payload["filters"]["estado"] == "Todo"
    assert payload["filters"]["labels"] == ["back"]
    assert payload["results"][0]["key"] == "CONTROLGOV-142"
    assert payload["results"][0]["state"] == "Todo"
    assert payload["results"][0]["labels"] == ["back"]
    assert payload["results"][0]["assignees"] == [{"id": USER_ID}]
    assert EMAIL not in stdout


def test_listar_label_suporte(env, api: FakePlane) -> None:
    result = invoke(["card", "listar", "SUPORTE", "--label", "controlegov"])
    stdout, stderr = outs(result)
    assert result.exit_code == 0, (stdout, stderr, result.exception)
    payload = json.loads(stdout)
    assert payload["project"]["identifier"] == "SUPORTE"
    assert payload["count"] == 1
    assert payload["results"][0]["key"] == "SUPORTE-1645"
    assert payload["results"][0]["labels"] == ["Controlegov"]


def test_listar_estado_invalido(env, api: FakePlane) -> None:
    result = invoke(["card", "listar", "CONTROLGOV", "--estado", "Fechado"])
    stdout, stderr = outs(result)
    assert result.exit_code != 0
    assert "Fechado" in stderr
    assert "Estados válidos:" in stderr
    assert "In Review" in stderr
    assert "QA" in stderr
    assert not any(path.endswith("/work-items/") for _method, path in api.calls)
    assert stdout.strip() == ""


def test_listar_projeto_e_label_inexistentes(env, api: FakePlane) -> None:
    missing = invoke(["card", "listar", "NAOEXISTE"])
    _stdout, stderr = outs(missing)
    assert missing.exit_code != 0
    assert "não encontrado" in stderr
    assert "CONTROLGOV" in stderr
    assert "SUPORTE" in stderr

    label = invoke(["card", "listar", "CONTROLGOV", "--label", "inexistente"])
    _stdout, stderr = outs(label)
    assert label.exit_code != 0
    assert "não encontrada" in stderr
    assert "back" in stderr


def test_comentar_publica_html_e_devolve_url(env, api: FakePlane) -> None:
    result = invoke(
        ["card", "comentar", "CONTROLGOV-142", "--body", "Subi o ajuste em **review**."]
    )
    stdout, stderr = outs(result)
    assert result.exit_code == 0, (stdout, stderr, result.exception)
    payload = json.loads(stdout)
    assert payload["id"] == CREATED_COMMENT
    assert payload["key"] == "CONTROLGOV-142"
    assert payload["url"].endswith(f"/browse/CONTROLGOV-142#comment-{CREATED_COMMENT}")
    posts = [item for item in api.writes if item[0] == "POST"]
    assert len(posts) == 1
    method, path, body = posts[0]
    assert method == "POST"
    assert path.endswith(f"/work-items/{ITEM_ID}/comments/")
    assert "<strong>review</strong>" in body["comment_html"]
    assert TOKEN not in stdout


def test_comentar_body_file_e_dry_run(env, api: FakePlane) -> None:
    path = env / "comentario.md"
    path.write_text("via **arquivo**\n", encoding="utf-8")
    filed = invoke(["card", "comentar", "CONTROLGOV-142", "--body-file", str(path)])
    stdout, stderr = outs(filed)
    assert filed.exit_code == 0, (stdout, stderr, filed.exception)
    assert "<strong>arquivo</strong>" in api.writes[-1][2]["comment_html"]

    dry = invoke(
        [
            "card",
            "comentar",
            "CONTROLGOV-142",
            "--body",
            "<script>alert(1)</script>",
            "--dry-run",
        ]
    )
    stdout, stderr = outs(dry)
    assert dry.exit_code == 0, (stdout, stderr, dry.exception)
    payload = json.loads(stdout)
    assert payload["dry_run"] is True
    assert "<script>" not in payload["comment_html"]
    assert "alert(1)" in payload["comment_html"]
    assert "Dry-run" in stderr
    assert sum(1 for item in api.writes if item[0] == "POST") == 1


def test_comentar_sem_texto(env, api: FakePlane) -> None:
    result = invoke(["card", "comentar", "CONTROLGOV-142"])
    _stdout, stderr = outs(result)
    assert result.exit_code != 0
    assert "--body" in stderr
    assert api.calls == []


def test_estado_atualiza_pelo_nome(env, api: FakePlane) -> None:
    result = invoke(["card", "estado", "CONTROLGOV-142", "in progress"])
    stdout, stderr = outs(result)
    assert result.exit_code == 0, (stdout, stderr, result.exception)
    payload = json.loads(stdout)
    assert payload["state"] == "In Progress"
    assert payload["state_id"] == PROGRESS_ID
    assert payload["key"] == "CONTROLGOV-142"
    patches = [item for item in api.writes if item[0] == "PATCH"]
    assert len(patches) == 1
    _method, path, body = patches[0]
    assert path.endswith(f"/work-items/{ITEM_ID}/")
    assert body == {"state": PROGRESS_ID}
    assert EMAIL not in stdout
    assert TOKEN not in stdout


def test_estado_invalido_lista_os_validos(env, api: FakePlane) -> None:
    result = invoke(["card", "estado", "CONTROLGOV-142", "Fechado"])
    stdout, stderr = outs(result)
    assert result.exit_code != 0
    assert "Fechado" in stderr
    assert "Estados válidos:" in stderr
    for name in ("Todo", "In Progress", "In Review", "QA"):
        assert name in stderr
    assert not any(method == "PATCH" for method, _path in api.calls)
    assert stdout.strip() == ""


def test_estado_dry_run_nao_altera(env, api: FakePlane) -> None:
    result = invoke(["card", "estado", "CONTROLGOV-142", "QA", "--dry-run"])
    stdout, stderr = outs(result)
    assert result.exit_code == 0, (stdout, stderr, result.exception)
    payload = json.loads(stdout)
    assert payload["dry_run"] is True
    assert payload["from"] == "Todo"
    assert payload["to"] == "QA"
    assert payload["state_id"] == QA_ID
    assert "Dry-run" in stderr
    assert not any(method == "PATCH" for method, _path in api.calls)


def _client_with(handler) -> PlaneClient:
    client = PlaneClient("https://plane.example", TOKEN, "acme")
    client._http.close()
    client._http = httpx.Client(
        base_url=client.base_url,
        transport=httpx.MockTransport(handler),
    )
    return client


def test_comentario_e_estado_caem_para_issues() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        path = request.url.path
        if request.method == "POST" and path.endswith(f"/work-items/{ITEM_ID}/comments/"):
            return httpx.Response(404, json={"detail": "not found"})
        if request.method == "POST" and path.endswith(f"/issues/{ITEM_ID}/comments/"):
            return httpx.Response(201, json={"id": CREATED_COMMENT, "comment_html": "<p>oi</p>"})
        if request.method == "GET" and path.endswith(f"/work-items/{ITEM_ID}/comments/"):
            return httpx.Response(404, json={"detail": "not found"})
        if request.method == "GET" and path.endswith(f"/issues/{ITEM_ID}/comments/"):
            return _page([{"id": COMMENT_OLD, "comment_html": "<p>oi</p>"}])
        if request.method == "PATCH" and path.endswith(f"/work-items/{ITEM_ID}/"):
            return httpx.Response(404, json={"detail": "not found"})
        if request.method == "PATCH" and path.endswith(f"/issues/{ITEM_ID}/"):
            return _json({"id": ITEM_ID, "state": PROGRESS_ID, "name": "Ajustar"})
        return httpx.Response(404, json={"detail": path})

    client = _client_with(handler)
    try:
        created = client.create_comment(CG_ID, ITEM_ID, "<p>oi</p>")
        comments = client.list_comments(CG_ID, ITEM_ID)
        updated = client.update_work_item(CG_ID, ITEM_ID, state=PROGRESS_ID)
    finally:
        client.close()
    assert created["id"] == CREATED_COMMENT
    assert comments[0]["id"] == COMMENT_OLD
    assert updated["state"] == PROGRESS_ID
    paths = [path for _method, path in calls]
    assert any(path.endswith(f"/work-items/{ITEM_ID}/comments/") for path in paths)
    assert any(path.endswith(f"/issues/{ITEM_ID}/comments/") for path in paths)
    assert any(path.endswith(f"/issues/{ITEM_ID}/") for path in paths)
