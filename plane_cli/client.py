from __future__ import annotations

import re
import unicodedata
import uuid
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin

import httpx

UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
ISSUE_KEY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9]*)-(\d+)$")


def _format_api_error(status_code: int, method: str, path: str, body: Any) -> str:
    detail = ""
    if isinstance(body, dict):
        detail = str(body.get("detail") or body.get("error") or "")
    if status_code in (401, 403) and "not valid" in detail.lower():
        return (
            "Token do Plane rejeitado (PLANE_API_KEY inválido, expirado ou revogado).\n"
            "O valor no .env precisa ser o segredo mostrado uma única vez ao criar o token, "
            "não o ID que aparece na lista.\n"
            "No Plane: Profile Settings → Personal Access Tokens → Add personal access token.\n"
            "Copie o valor completo (geralmente começa com plane_api_) para PLANE_API_KEY e rode de novo."
        )
    return f"Plane API {status_code} em {method} {path}: {body}"


class PlaneAPIError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None, body: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


def is_uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, TypeError, AttributeError):
        return bool(UUID_RE.match(str(value or "")))


def identifiers_compatible(requested: str, project_identifier: str) -> bool:
    """Aceita igualdade ou prefixo (SUP vs SUPORTE). Rejeita FOO vs SUPORTE."""
    left = requested.strip().lower()
    right = str(project_identifier or "").strip().lower()
    if not left or not right:
        return False
    if left == right:
        return True
    if min(len(left), len(right)) < 3:
        return False
    return left.startswith(right) or right.startswith(left)


def identifier_lookup_keys(
    requested: str, project_identifier: str, sequence_id: int
) -> list[str]:
    keys: list[str] = []
    seen: set[str] = set()
    for ident in (project_identifier, requested):
        ident = str(ident or "").strip()
        if not ident:
            continue
        key = f"{ident}-{sequence_id}"
        marker = key.lower()
        if marker not in seen:
            seen.add(marker)
            keys.append(key)
    return keys


def parse_issue_key(value: str) -> tuple[str, int] | None:
    raw = value.strip()
    match = ISSUE_KEY_RE.match(raw)
    if match:
        return match.group(1), int(match.group(2))
    if "-" not in raw:
        return None
    identifier, maybe_seq = raw.rsplit("-", 1)
    if identifier and maybe_seq.isdigit():
        return identifier, int(maybe_seq)
    return None


def label_names_from(item: dict[str, Any], project_labels: list[dict[str, Any]]) -> list[str]:
    labels = item.get("labels") or item.get("label_details") or []
    by_id = {str(label.get("id")): str(label.get("name") or "") for label in project_labels}
    names: list[str] = []
    for label in labels:
        if isinstance(label, dict):
            name = label.get("name")
            if name:
                names.append(str(name))
                continue
            label_id = str(label.get("id") or "")
        else:
            label_id = str(label)
        name = by_id.get(label_id)
        if name:
            names.append(name)
    return names


def _results(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("results", "work_items", "issues"):
            results = data.get(key)
            if isinstance(results, list):
                return results
    return []


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def plain_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        value = value.get("html") or value.get("text") or ""
    raw = str(value)
    parser = _HTMLTextExtractor()
    try:
        parser.feed(raw)
        text = " ".join(parser.parts)
    except Exception:
        text = re.sub(r"<[^>]+>", " ", raw)
    return " ".join(unescape(text).split())


def work_item_description(item: dict[str, Any]) -> str:
    for key in ("description_stripped", "description_html", "description"):
        text = plain_text(item.get(key))
        if text:
            return text
    return ""


def normalize_search_text(value: Any) -> str:
    text = plain_text(value).casefold()
    return "".join(
        char
        for char in unicodedata.normalize("NFKD", text)
        if not unicodedata.combining(char)
    )


def work_item_matches(item: dict[str, Any], query: str) -> bool:
    needle = normalize_search_text(query)
    if not needle:
        return False
    haystack = normalize_search_text(
        f"{item.get('name') or ''} {work_item_description(item)}"
    )
    return needle in haystack


def description_excerpt(item: dict[str, Any], limit: int = 220) -> str:
    text = work_item_description(item)
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def deduplicate_project_items(
    entries: list[tuple[str, dict[str, Any]]],
) -> list[tuple[str, dict[str, Any]]]:
    unique: list[tuple[str, dict[str, Any]]] = []
    seen: set[tuple[str, str]] = set()
    for project_id, item in entries:
        item_id = str(item.get("id") or "")
        marker = (project_id, item_id)
        if not item_id or marker in seen:
            continue
        seen.add(marker)
        unique.append((project_id, item))
    return unique


def extract_issue(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise PlaneAPIError("Resposta inesperada da API do Plane.", body=data)
    for key in ("issue_detail", "issue"):
        nested = data.get(key)
        if isinstance(nested, dict) and nested.get("id"):
            return nested
    if data.get("id"):
        return data
    raise PlaneAPIError("A API não retornou o work item criado.", body=data)


class PlaneClient:
    def __init__(self, base_url: str, api_key: str, workspace_slug: str):
        self.base_url = base_url.rstrip("/")
        self.workspace_slug = workspace_slug
        self._item_segment = "work-items"
        self._http = httpx.Client(
            base_url=self.base_url,
            headers={
                "X-Api-Key": api_key,
                "Content-Type": "application/json",
            },
            timeout=30.0,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> PlaneClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _workspace_path(self, suffix: str) -> str:
        return f"/api/v1/workspaces/{self.workspace_slug}/{suffix.lstrip('/')}"

    def _project_path(self, project_id: str, suffix: str = "") -> str:
        base = f"projects/{project_id}/"
        if suffix:
            base += suffix.lstrip("/")
        return self._workspace_path(base)

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        request_kwargs: dict[str, Any] = {"json": json, "params": params}
        if timeout is not None:
            request_kwargs["timeout"] = timeout
        try:
            response = self._http.request(method, path, **request_kwargs)
        except httpx.TimeoutException as exc:
            raise PlaneAPIError(
                f"Tempo limite excedido ao acessar o Plane em {method} {path}.",
                status_code=504,
            ) from exc
        except httpx.RequestError as exc:
            raise PlaneAPIError(
                f"Falha de conexao com o Plane em {method} {path}: {exc}"
            ) from exc
        if response.status_code >= 400:
            body: Any
            try:
                body = response.json()
            except Exception:
                body = response.text
            raise PlaneAPIError(
                _format_api_error(response.status_code, method, path, body),
                status_code=response.status_code,
                body=body,
            )
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    def _get(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        return self._request("GET", path, params=params, timeout=timeout)

    def _post(self, path: str, json: dict[str, Any]) -> Any:
        return self._request("POST", path, json=json)

    def _try_item_paths(self, method: str, project_id: str, rest: str, **kwargs: Any) -> Any:
        """Tenta /work-items/ e, em 404, /issues/ (CE antigo)."""
        segments = [self._item_segment]
        if self._item_segment != "issues":
            segments.append("issues")
        last_error: PlaneAPIError | None = None
        for segment in segments:
            path = self._project_path(project_id, f"{segment}/{rest.lstrip('/')}" if rest else f"{segment}/")
            try:
                data = self._request(method, path, **kwargs)
            except PlaneAPIError as exc:
                if exc.status_code == 404:
                    last_error = exc
                    continue
                raise
            self._item_segment = segment
            return data
        if last_error:
            raise last_error
        raise PlaneAPIError("Falha ao chamar a API de work items.")

    def _paginate(
        self, path: str, *, extra_params: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        base = dict(extra_params or {})
        while True:
            params: dict[str, Any] = {**base, "per_page": 100}
            if cursor:
                params["cursor"] = cursor
            data = self._get(path, params=params)
            if isinstance(data, list):
                return data
            items.extend(_results(data))
            if not isinstance(data, dict) or not data.get("next_page_results"):
                break
            cursor = data.get("next_cursor") or None
            if not cursor:
                break
        return items

    def list_projects(self) -> list[dict[str, Any]]:
        return self._paginate(self._workspace_path("projects/"))

    def get_project(self, project_id: str) -> dict[str, Any]:
        data = self._get(self._project_path(project_id))
        if not isinstance(data, dict):
            raise PlaneAPIError("Projeto inválido na resposta da API.", body=data)
        return data

    def list_states(self, project_id: str) -> list[dict[str, Any]]:
        return self._paginate(self._project_path(project_id, "states/"))

    def list_labels(self, project_id: str) -> list[dict[str, Any]]:
        return self._paginate(self._project_path(project_id, "labels/"))

    def search_work_items(
        self, project_id: str, query: str, *, limit: int = 100
    ) -> list[dict[str, Any]]:
        query = query.strip()
        if not query:
            return []
        api_available = True
        try:
            data = self._get(
                self._workspace_path("work-items/search/"),
                params={
                    "search": query,
                    "project_id": project_id,
                    "workspace_search": "false",
                    "limit": limit,
                },
                timeout=5.0,
            )
            items = _results(data)
        except PlaneAPIError as exc:
            if exc.status_code not in (400, 404, 405, 504):
                raise
            api_available = False
            items = []

        matches = self._hydrate_and_filter_search_items(
            project_id, items, query, limit=limit
        )
        if matches:
            return matches

        # Algumas versões self-hosted respondem 200, mas não possuem índice
        # textual funcional. Nesses casos, a busca local garante o substring.
        if api_available or not items:
            items = self._list_work_items(project_id)
            return self._hydrate_and_filter_search_items(
                project_id, items, query, limit=limit
            )
        return []

    def _hydrate_and_filter_search_items(
        self,
        project_id: str,
        items: list[dict[str, Any]],
        query: str,
        *,
        limit: int,
    ) -> list[dict[str, Any]]:
        matches: list[dict[str, Any]] = []
        for item in items:
            item_id = str(item.get("id") or "")
            if item_id and not work_item_description(item):
                try:
                    item = self.retrieve_work_item(project_id, item_id)
                except PlaneAPIError as exc:
                    if exc.status_code not in (400, 404):
                        raise
            if work_item_matches(item, query):
                matches.append(item)
                if len(matches) >= limit:
                    break
        return matches

    def me(self) -> dict[str, Any]:
        data = self._get("/api/v1/users/me/")
        if not isinstance(data, dict):
            raise PlaneAPIError("Não foi possível obter o usuário autenticado.", body=data)
        return data

    def user_display_name(self, user: dict[str, Any] | None) -> str:
        if not user:
            return ""
        full = " ".join(
            part for part in (user.get("first_name"), user.get("last_name")) if part
        ).strip()
        return str(
            user.get("display_name")
            or full
            or user.get("email")
            or user.get("id")
            or ""
        )

    def creator_id(self, item: dict[str, Any]) -> str | None:
        for key in ("created_by_detail", "created_by"):
            value = item.get(key)
            if isinstance(value, dict) and value.get("id"):
                return str(value["id"])
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    def retrieve_work_item(self, project_id: str, item_ref: str) -> dict[str, Any]:
        item_ref = item_ref.strip()
        if is_uuid(item_ref):
            try:
                data = self._try_item_paths(
                    "GET",
                    project_id,
                    f"{item_ref}/",
                    params={"expand": "labels,state,assignees"},
                )
            except PlaneAPIError as exc:
                if exc.status_code not in (400, 404):
                    raise
                data = self._try_item_paths("GET", project_id, f"{item_ref}/")
            return extract_issue(data)

        parsed = parse_issue_key(item_ref)
        if not parsed:
            raise PlaneAPIError(
                f"Identificador inválido: {item_ref!r}. Use um UUID ou a chave do chamado (ex.: SUP-123)."
            )
        identifier, sequence_id = parsed
        project = self.get_project(project_id)
        project_identifier = str(project.get("identifier") or "")
        if project_identifier and not identifiers_compatible(identifier, project_identifier):
            raise PlaneAPIError(
                f"A chave {item_ref} não pertence ao projeto {project_identifier} "
                f"(prefixo informado: {identifier})."
            )
        for key in identifier_lookup_keys(identifier, project_identifier, sequence_id):
            found = self._retrieve_by_identifier_key(key)
            if found and found.get("id"):
                return self.retrieve_work_item(project_id, str(found["id"]))
        item_id = self._find_work_item_id_by_sequence(project_id, sequence_id)
        if item_id:
            return self.retrieve_work_item(project_id, item_id)
        raise PlaneAPIError(
            f"Work item {item_ref} não encontrado no projeto {project_id}."
        )

    def _retrieve_by_identifier_key(self, key: str) -> dict[str, Any] | None:
        for segment in ("work-items", "issues"):
            try:
                data = self._get(self._workspace_path(f"{segment}/{key}/"))
            except PlaneAPIError as exc:
                if exc.status_code in (400, 404):
                    continue
                raise
            try:
                return extract_issue(data)
            except PlaneAPIError:
                continue
        return None

    def _find_work_item_id_by_sequence(self, project_id: str, sequence_id: int) -> str | None:
        for segment in (self._item_segment, "issues"):
            if segment != self._item_segment and self._item_segment == "issues":
                continue
            try:
                data = self._get(
                    self._project_path(project_id, f"{segment}/"),
                    params={"sequence_id": sequence_id, "per_page": 20},
                )
            except PlaneAPIError as exc:
                if exc.status_code == 404:
                    continue
                raise
            self._item_segment = segment
            items = data if isinstance(data, list) else _results(data)
            matches = [
                item
                for item in items
                if int(item.get("sequence_id") or 0) == sequence_id and item.get("id")
            ]
            if matches:
                return str(matches[0]["id"])
            sequences = {int(item.get("sequence_id") or 0) for item in items}
            filter_ignored = bool(items) and (len(items) >= 20 or len(sequences) > 1)
            if not filter_ignored:
                return None
            break
        for item in self._list_work_items(project_id):
            if int(item.get("sequence_id") or 0) == sequence_id and item.get("id"):
                return str(item["id"])
        return None

    def _list_work_items(
        self, project_id: str, *, extra_params: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        try:
            return self._paginate(
                self._project_path(project_id, f"{self._item_segment}/"),
                extra_params=extra_params,
            )
        except PlaneAPIError as exc:
            if exc.status_code != 404 or self._item_segment == "issues":
                raise
            self._item_segment = "issues"
            return self._paginate(
                self._project_path(project_id, "issues/"),
                extra_params=extra_params,
            )

    def list_work_items(self, project_id: str) -> list[dict[str, Any]]:
        """Lista os work items do projeto.

        Pede ``expand=labels,assignees`` (API v1). Se a instância rejeitar o
        expand com 400, repete a listagem sem ele. Estado continua como UUID
        e é resolvido à parte por ``list_states``.
        """
        try:
            return self._list_work_items(
                project_id, extra_params={"expand": "labels,assignees"}
            )
        except PlaneAPIError as exc:
            if exc.status_code != 400:
                raise
            return self._list_work_items(project_id)

    def _paginate_item(
        self,
        project_id: str,
        rest: str,
        *,
        extra_params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        segments = [self._item_segment]
        if self._item_segment != "issues":
            segments.append("issues")
        last_error: PlaneAPIError | None = None
        for segment in segments:
            path = self._project_path(project_id, f"{segment}/{rest.lstrip('/')}")
            try:
                data = self._paginate(path, extra_params=extra_params)
            except PlaneAPIError as exc:
                if exc.status_code == 404:
                    last_error = exc
                    continue
                raise
            self._item_segment = segment
            return data
        if last_error:
            raise last_error
        raise PlaneAPIError("Falha ao chamar a API de work items.")

    def list_comments(self, project_id: str, work_item_id: str) -> list[dict[str, Any]]:
        """Lista comentários do work item.

        GET /api/v1/workspaces/{slug}/projects/{id}/work-items/{item}/comments/
        Em 404, tenta /issues/{item}/comments/ (rota antiga da mesma API v1).
        """
        rest = f"{work_item_id}/comments/"
        try:
            return self._paginate_item(project_id, rest, extra_params={"expand": "actor"})
        except PlaneAPIError as exc:
            if exc.status_code != 400:
                raise
            return self._paginate_item(project_id, rest)

    def create_comment(
        self, project_id: str, work_item_id: str, comment_html: str
    ) -> dict[str, Any]:
        """Cria um comentário com HTML.

        POST .../work-items/{item}/comments/ body ``{"comment_html": "..."}``.
        Em 404, ``_try_item_paths`` repete em /issues/{item}/comments/.
        """
        data = self._try_item_paths(
            "POST",
            project_id,
            f"{work_item_id}/comments/",
            json={"comment_html": comment_html},
        )
        if not isinstance(data, dict) or not data.get("id"):
            raise PlaneAPIError("A API não retornou o comentário criado.", body=data)
        return data

    def create_intake(
        self,
        project_id: str,
        *,
        name: str,
        description_html: str,
        priority: str,
        labels: list[str] | None = None,
        assignees: list[str] | None = None,
    ) -> dict[str, Any]:
        payload = {
            "issue": {
                "name": name,
                "description_html": description_html,
                "priority": priority,
            }
        }
        if labels:
            payload["issue"]["labels"] = labels
        if assignees:
            payload["issue"]["assignees"] = assignees
        data = self._post(self._project_path(project_id, "intake-issues/"), payload)
        return extract_issue(data)

    def create_work_item(
        self,
        project_id: str,
        *,
        name: str,
        description_html: str,
        priority: str,
        parent: str | None = None,
        state: str | None = None,
        labels: list[str] | None = None,
        created_by: str | None = None,
        assignees: list[str] | None = None,
        start_date: str | None = None,
        target_date: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": name,
            "description_html": description_html,
            "priority": priority,
        }
        if parent:
            payload["parent"] = parent
        if state:
            payload["state"] = state
        if labels:
            payload["labels"] = labels
        if created_by:
            payload["created_by"] = created_by
        if assignees:
            payload["assignees"] = assignees
        if start_date:
            payload["start_date"] = start_date
        if target_date:
            payload["target_date"] = target_date
        try:
            data = self._try_item_paths("POST", project_id, "", json=payload)
        except PlaneAPIError as exc:
            if assignees and exc.status_code in (400, 403):
                payload.pop("assignees", None)
                data = self._try_item_paths("POST", project_id, "", json=payload)
                item = extract_issue(data)
                item["_assignees_dropped"] = True
                return item
            raise
        return extract_issue(data)

    def update_work_item(
        self,
        project_id: str,
        work_item_id: str,
        **fields: Any,
    ) -> dict[str, Any]:
        """PATCH .../work-items/{id}/ (fallback /issues/{id}/).

        O estado entra como UUID no campo ``state``, o mesmo usado em
        ``create_work_item``.
        """
        data = self._try_item_paths(
            "PATCH",
            project_id,
            f"{work_item_id}/",
            json=fields,
        )
        return extract_issue(data) if isinstance(data, dict) else {"id": work_item_id, **fields}

    def create_relation(
        self,
        project_id: str,
        work_item_id: str,
        related_id: str,
        *,
        relation_type: str = "relates_to",
    ) -> Any:
        payload = {"relation_type": relation_type, "issues": [related_id]}
        try:
            return self._try_item_paths(
                "POST",
                project_id,
                f"{work_item_id}/relations/",
                json=payload,
            )
        except PlaneAPIError as exc:
            if exc.status_code not in (400, 404):
                raise
            alt = {"relation_type": relation_type, "related_list": [related_id]}
            return self._try_item_paths(
                "POST",
                project_id,
                f"{work_item_id}/relations/",
                json=alt,
            )

    def create_link(
        self,
        project_id: str,
        work_item_id: str,
        *,
        title: str,
        url: str,
    ) -> Any:
        payload = {"title": title, "url": url}
        return self._try_item_paths("POST", project_id, f"{work_item_id}/links/", json=payload)

    def relate_or_link(
        self,
        *,
        tech_project_id: str,
        tech_item: dict[str, Any],
        support_project_id: str,
        support_item: dict[str, Any],
        relation_type: str = "implements",
    ) -> dict[str, Any]:
        tech_id = str(tech_item["id"])
        support_id = str(support_item["id"])
        support_url = self.work_item_url(support_project_id, support_item)
        tech_url = self.work_item_url(tech_project_id, tech_item)
        tried: list[str] = []
        last_error: PlaneAPIError | None = None
        for candidate in (relation_type, "relates_to"):
            if candidate in tried:
                continue
            tried.append(candidate)
            try:
                relation = self.create_relation(
                    tech_project_id,
                    tech_id,
                    support_id,
                    relation_type=candidate,
                )
                return {"type": candidate, "data": relation}
            except PlaneAPIError as exc:
                last_error = exc
                if exc.status_code not in (400, 404):
                    break

        links = []
        try:
            links.append(
                self.create_link(
                    tech_project_id,
                    tech_id,
                    title=f"Demanda de origem ({relation_type})",
                    url=support_url,
                )
            )
            links.append(
                self.create_link(
                    support_project_id,
                    support_id,
                    title="Demanda técnica",
                    url=tech_url,
                )
            )
        except PlaneAPIError as link_exc:
            raise PlaneAPIError(
                f"Não foi possível criar a relação {relation_type} nem o link de fallback. "
                f"Relação: {last_error}. Link: {link_exc}"
            ) from link_exc
        return {
            "type": "link_fallback",
            "requested": relation_type,
            "reason": str(last_error) if last_error else "",
            "data": links,
        }

    def issue_key(self, item: dict[str, Any], project: dict[str, Any] | None = None) -> str:
        identifier = None
        if project:
            identifier = project.get("identifier")
        identifier = identifier or item.get("project_detail", {}).get("identifier")
        sequence = item.get("sequence_id")
        if identifier and sequence is not None:
            return f"{identifier}-{sequence}"
        return str(item.get("id") or "")

    def work_item_url(self, project_id: str, item: dict[str, Any], project: dict[str, Any] | None = None) -> str:
        identifier = None
        if project:
            identifier = project.get("identifier")
        identifier = identifier or item.get("project_detail", {}).get("identifier")
        sequence = item.get("sequence_id")
        if identifier and sequence is not None:
            return urljoin(self.base_url + "/", f"{self.workspace_slug}/browse/{identifier}-{sequence}")
        item_id = item.get("id")
        return urljoin(
            self.base_url + "/",
            f"{self.workspace_slug}/projects/{project_id}/issues/{item_id}",
        )

    def label_names(self, item: dict[str, Any], project_labels: list[dict[str, Any]]) -> list[str]:
        return label_names_from(item, project_labels)

    def comment_url(
        self,
        project_id: str,
        item: dict[str, Any],
        comment_id: str,
        project: dict[str, Any] | None = None,
    ) -> str:
        return f"{self.work_item_url(project_id, item, project)}#comment-{comment_id}"

    def summarize(self, project_id: str, item: dict[str, Any], project: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "id": item.get("id"),
            "name": item.get("name"),
            "sequence_id": item.get("sequence_id"),
            "priority": item.get("priority"),
            "project_id": project_id,
            "url": self.work_item_url(project_id, item, project),
        }
