"""Leitura e atualização de cards do Plane, sem LLM.

A formatação abaixo é o contrato JSON dos comandos `card`. Ela não inclui
e-mail, avatar nem o token da API.
"""

from __future__ import annotations

import re
from typing import Any

from plane_cli.client import (
    PlaneAPIError,
    PlaneClient,
    identifiers_compatible,
    is_uuid,
    label_names_from,
    parse_issue_key,
)
from plane_cli.html import html_to_plain

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class CardError(Exception):
    """Erro de uso de um comando de card. A mensagem vai para o stderr."""


def public_name(user: dict[str, Any]) -> str:
    """Nome exibível sem cair para e-mail."""
    full = " ".join(
        part
        for part in (
            str(user.get("first_name") or "").strip(),
            str(user.get("last_name") or "").strip(),
        )
        if part
    ).strip()
    display = str(user.get("display_name") or "").strip()
    if display and not _EMAIL_RE.match(display):
        return display
    if full and not _EMAIL_RE.match(full):
        return full
    return ""


def person_from(value: Any) -> dict[str, str] | None:
    if isinstance(value, dict):
        person: dict[str, str] = {}
        identifier = str(value.get("id") or "").strip()
        name = public_name(value)
        if identifier:
            person["id"] = identifier
        if name:
            person["name"] = name
        return person or None
    if isinstance(value, str) and value.strip():
        return {"id": value.strip()}
    return None


def assignees_from(item: dict[str, Any]) -> list[dict[str, str]]:
    raw = item.get("assignees")
    if not raw:
        raw = item.get("assignee_details") or []
    people: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in raw:
        person = person_from(entry)
        if not person:
            continue
        marker = person.get("id") or person.get("name") or ""
        if not marker or marker in seen:
            continue
        seen.add(marker)
        people.append(person)
    return people


def item_state_id(item: dict[str, Any]) -> str:
    state = item.get("state")
    if isinstance(state, dict):
        return str(state.get("id") or "")
    if isinstance(state, str) and is_uuid(state):
        return state
    detail = item.get("state_detail")
    if isinstance(detail, dict):
        return str(detail.get("id") or "")
    return ""


def item_state_name(item: dict[str, Any], states_by_id: dict[str, dict[str, Any]]) -> str:
    state = item.get("state")
    if isinstance(state, dict) and state.get("name"):
        return str(state["name"])
    if isinstance(state, str) and state.strip() and not is_uuid(state):
        return state.strip()
    detail = item.get("state_detail")
    if isinstance(detail, dict) and detail.get("name"):
        return str(detail["name"])
    return str((states_by_id.get(item_state_id(item)) or {}).get("name") or "")


def item_label_ids(item: dict[str, Any]) -> set[str]:
    found: set[str] = set()
    for label in item.get("labels") or item.get("label_details") or []:
        if isinstance(label, dict):
            if label.get("id"):
                found.add(str(label["id"]))
        elif label:
            found.add(str(label))
    return found


def format_state(state: dict[str, Any]) -> str:
    name = str(state.get("name") or "").strip()
    group = str(state.get("group") or "").strip()
    if name and group:
        return f"{name} ({group})"
    return name


def format_states(states: list[dict[str, Any]]) -> str:
    ordered = sorted(
        states,
        key=lambda item: (item.get("sequence") or 0, str(item.get("name") or "").casefold()),
    )
    parts = [format_state(state) for state in ordered if str(state.get("name") or "").strip()]
    return ", ".join(parts)


def resolve_state(states: list[dict[str, Any]], name: str) -> dict[str, Any]:
    """Casa o nome do estado sem diferenciar maiúsculas. Levanta CardError se não achar."""
    target = name.strip()
    if not target:
        raise CardError("Informe o nome do estado.")
    folded = target.casefold()
    matches = [
        state
        for state in states
        if str(state.get("name") or "").strip().casefold() == folded
    ]
    exact = [state for state in matches if str(state.get("name") or "").strip() == target]
    chosen = exact if len(exact) == 1 else matches
    if len(chosen) == 1:
        state = chosen[0]
        if not state.get("id"):
            raise CardError(f"O estado {target!r} não tem id na API do Plane.")
        return state
    listing = format_states(states)
    if not chosen:
        suffix = f" Estados válidos: {listing}." if listing else " Nenhum estado cadastrado."
        raise CardError(f"Estado {target!r} não existe neste projeto.{suffix}")
    raise CardError(
        f"Estado {target!r} corresponde a mais de um estado: {format_states(chosen)}."
    )


def state_matches(item: dict[str, Any], state: dict[str, Any], states_by_id: dict[str, dict[str, Any]]) -> bool:
    wanted_id = str(state.get("id") or "")
    found_id = item_state_id(item)
    if found_id:
        return found_id == wanted_id
    found_name = item_state_name(item, states_by_id)
    wanted_name = str(state.get("name") or "")
    return bool(found_name) and found_name.casefold() == wanted_name.casefold()


def labels_match(
    item: dict[str, Any],
    label_ids: list[str],
    label_names: list[str],
    project_labels: list[dict[str, Any]],
) -> bool:
    if not label_ids and not label_names:
        return True
    have_ids = item_label_ids(item)
    if label_ids and all(label_id in have_ids for label_id in label_ids):
        return True
    have_names = {name.casefold() for name in label_names_from(item, project_labels)}
    wanted = [name.casefold() for name in label_names if name]
    return bool(wanted) and all(name in have_names for name in wanted)


def filter_work_items(
    items: list[dict[str, Any]],
    *,
    state: dict[str, Any] | None = None,
    label_ids: list[str] | None = None,
    label_names: list[str] | None = None,
    project_labels: list[dict[str, Any]] | None = None,
    states: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    states_by_id = {str(item.get("id")): item for item in (states or []) if item.get("id")}
    wanted_ids = list(label_ids or [])
    wanted_names = list(label_names or [])
    labels = project_labels or []
    matched: list[dict[str, Any]] = []
    for item in items:
        if state is not None and not state_matches(item, state, states_by_id):
            continue
        if not labels_match(item, wanted_ids, wanted_names, labels):
            continue
        matched.append(item)
    return matched


def description_text(item: dict[str, Any]) -> str:
    for key in ("description_html", "description_stripped", "description"):
        value = item.get(key)
        if isinstance(value, dict):
            value = value.get("html") or value.get("text") or ""
        if not value:
            continue
        text = html_to_plain(str(value))
        if text:
            return text
    return ""


def comment_text(comment: dict[str, Any]) -> str:
    for key in ("comment_html", "comment_stripped", "comment"):
        value = comment.get(key)
        if isinstance(value, dict):
            value = value.get("html") or value.get("text") or ""
        if not value:
            continue
        text = html_to_plain(str(value))
        if text:
            return text
    return ""


def comment_actor(comment: dict[str, Any]) -> dict[str, str] | None:
    for key in ("actor", "actor_detail", "created_by_detail", "created_by"):
        if comment.get(key) in (None, ""):
            continue
        person = person_from(comment.get(key))
        if person:
            return person
    return None


def present_card(
    client: PlaneClient,
    project: dict[str, Any],
    item: dict[str, Any],
    *,
    states: list[dict[str, Any]],
    labels: list[dict[str, Any]],
) -> dict[str, Any]:
    states_by_id = {str(state.get("id")): state for state in states if state.get("id")}
    state_id = item_state_id(item)
    project_id = str(project.get("id") or item.get("project") or "")
    return {
        "id": item.get("id"),
        "key": client.issue_key(item, project),
        "name": item.get("name"),
        "sequence_id": item.get("sequence_id"),
        "priority": item.get("priority"),
        "state": item_state_name(item, states_by_id) or None,
        "state_id": state_id or None,
        "labels": label_names_from(item, labels),
        "assignees": assignees_from(item),
        "project_id": project_id,
        "url": client.work_item_url(project_id, item, project),
    }


def present_comments(
    client: PlaneClient,
    project: dict[str, Any],
    item: dict[str, Any],
    comments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    project_id = str(project.get("id") or "")
    ordered = sorted(
        enumerate(comments),
        key=lambda pair: (str(pair[1].get("created_at") or "9999-99-99"), pair[0]),
    )
    rows: list[dict[str, Any]] = []
    for _, comment in ordered:
        comment_id = str(comment.get("id") or "")
        rows.append(
            {
                "id": comment.get("id"),
                "text": comment_text(comment),
                "created_at": comment.get("created_at"),
                "actor": comment_actor(comment),
                "url": (
                    client.comment_url(project_id, item, comment_id, project) if comment_id else None
                ),
            }
        )
    return rows


def resolve_project(client: PlaneClient, ref: str) -> dict[str, Any]:
    ref = ref.strip()
    if not ref:
        raise PlaneAPIError("Informe o projeto (identifier ou UUID).")
    if is_uuid(ref):
        return client.get_project(ref)
    projects = client.list_projects()
    exact = [
        project
        for project in projects
        if str(project.get("identifier") or "").strip().casefold() == ref.casefold()
    ]
    if len(exact) == 1:
        return exact[0]
    by_name = [
        project
        for project in projects
        if str(project.get("name") or "").strip().casefold() == ref.casefold()
    ]
    if len(by_name) == 1:
        return by_name[0]
    compatible = [
        project
        for project in projects
        if identifiers_compatible(ref, str(project.get("identifier") or ""))
    ]
    if len(compatible) == 1:
        return compatible[0]
    available = ", ".join(
        sorted(
            str(project.get("identifier") or project.get("name") or "")
            for project in projects
            if project.get("identifier") or project.get("name")
        )
    )
    if not compatible:
        suffix = f" Projetos: {available}." if available else ""
        raise PlaneAPIError(f"Projeto {ref!r} não encontrado.{suffix}")
    names = ", ".join(str(project.get("identifier") or "") for project in compatible)
    raise PlaneAPIError(
        f"Projeto {ref!r} é ambíguo ({names}). Informe o identifier completo."
    )


def locate_work_item(
    client: PlaneClient, ref: str, projeto: str | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Acha o projeto e o work item a partir da chave (CONTROLGOV-142) ou de um UUID."""
    ref = ref.strip()
    parsed = None if is_uuid(ref) else parse_issue_key(ref)
    if parsed:
        identifier, _sequence = parsed
        project = resolve_project(client, projeto or identifier)
        item = client.retrieve_work_item(str(project["id"]), ref)
        if not project.get("identifier"):
            project = client.get_project(str(project["id"]))
        return project, item
    if is_uuid(ref):
        if projeto:
            project = resolve_project(client, projeto)
            item = client.retrieve_work_item(str(project["id"]), ref)
            if not project.get("identifier"):
                project = client.get_project(str(project["id"]))
            return project, item
        for project in client.list_projects():
            project_id = str(project.get("id") or "")
            if not project_id:
                continue
            try:
                item = client.retrieve_work_item(project_id, ref)
            except PlaneAPIError as exc:
                if exc.status_code == 404:
                    continue
                raise
            if not project.get("identifier"):
                project = client.get_project(project_id)
            return project, item
        raise PlaneAPIError(f"Work item {ref} não encontrado.")
    raise PlaneAPIError(
        f"Identificador inválido: {ref!r}. Use a chave do card (ex.: CONTROLGOV-142) ou um UUID."
    )
