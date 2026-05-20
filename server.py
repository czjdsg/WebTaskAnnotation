#!/usr/bin/env python3
from __future__ import annotations

import argparse
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import posixpath
from pathlib import Path
import tempfile
from typing import Any
import urllib.parse


PACKAGE_ROOT = Path(__file__).resolve().parent
DEFAULT_TASKS_PATH = PACKAGE_ROOT / "tasks" / "tasks.jsonl"
DEFAULT_ANNOTATIONS_PATH = PACKAGE_ROOT / "annotations" / "annotations.json"
STATIC_ROOT = PACKAGE_ROOT / "static"
INDEX_HTML = STATIC_ROOT / "index.html"

VALID_ANNOTATION_TYPES = {"static_answer", "target_urls", "defer_framework", "operation_key_points", "UA"}
ANSWER_SIDE_TYPES = {"static_answer", "target_urls", "defer_framework"}
TYPE_ID_MAP = {
    "1": "static_answer",
    "2": "target_urls",
    "3": "defer_framework",
    "4": "operation_key_points",
    "ua": "UA",
    "UA": "UA",
    "answer_keywords": "static_answer",
    "direct_answer": "static_answer",
    "webpage_content": "target_urls",
    "step_key_points": "operation_key_points",
    "intermediate_steps": "operation_key_points",
    "custom_method": "defer_framework",
}
PUBLIC_TYPE_IDS = {
    "static_answer": 1,
    "target_urls": 2,
    "defer_framework": 3,
    "operation_key_points": 4,
}
TYPE_LABELS = {
    "static_answer": "1. 静态标准答案",
    "target_urls": "2. 目标 URL",
    "defer_framework": "3. 轨迹证据核验",
    "operation_key_points": "4. 页面状态验证",
    "UA": "UA. 无法标注",
}


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except Exception:
                continue
            if isinstance(item, dict):
                rows.append(item)
    return rows


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(path.parent), delete=False) as f:
        tmp_path = Path(f.name)
        f.write(text)
    tmp_path.replace(path)


def normalize_text_list(value: Any) -> list[str]:
    if value is None:
        return []
    raw = value if isinstance(value, list) else [value]
    rows: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if text:
            rows.append(text)
    return rows


def normalize_annotation_type(value: Any) -> str:
    raw = str(value or "").strip()
    return TYPE_ID_MAP.get(raw, raw)


def normalize_annotation_types(value: Any) -> list[str]:
    if value is None:
        return []
    raw_items = value if isinstance(value, list) else [value]
    rows: list[str] = []
    for item in raw_items:
        annotation_type = normalize_annotation_type(item)
        if annotation_type and annotation_type not in rows:
            rows.append(annotation_type)
    if "UA" in rows:
        return ["UA"]
    return rows


def public_types(annotation_types: list[str]) -> list[int | str]:
    if "UA" in annotation_types:
        return ["UA"]
    rows: list[int | str] = []
    for annotation_type in annotation_types:
        type_id = PUBLIC_TYPE_IDS.get(annotation_type)
        if type_id is not None and type_id not in rows:
            rows.append(type_id)
    return rows


def normalize_page_states(value: Any) -> list[dict[str, str]]:
    if value is None:
        return []
    raw = value if isinstance(value, list) else [value]
    rows: list[dict[str, str]] = []
    for item in raw:
        timing = ""
        state = ""
        if isinstance(item, str):
            state = item.strip()
        elif isinstance(item, dict):
            timing = str(item.get("timing") or item.get("page_state_timing") or item.get("position") or "").strip().lower()
            state = str(item.get("state") or item.get("page_state") or item.get("description") or item.get("text") or "").strip()
        if timing not in {"final", "intermediate"}:
            timing = "final"
        if state:
            rows.append({"timing": timing, "state": state})
    return rows


def normalize_task_revision(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {
            "enabled": False,
            "question": "",
            "web": "",
            "domain": "",
            "reason": "",
        }
    return {
        "enabled": bool(value.get("enabled")),
        "question": str(value.get("question") or "").strip(),
        "web": str(value.get("web") or "").strip(),
        "domain": str(value.get("domain") or "").strip(),
        "reason": str(value.get("reason") or "").strip(),
    }


def annotation_status(annotation: dict[str, Any] | None) -> str:
    if not annotation:
        return "todo"
    annotation_types = normalize_annotation_types(annotation.get("annotation_types") or annotation.get("types"))
    if not annotation_types:
        return "draft" if annotation.get("task_revision", {}).get("enabled") else "todo"
    if annotation_types == ["UA"]:
        return "done" if str(annotation.get("reason") or "").strip() else "draft"
    if "static_answer" in annotation_types and not normalize_text_list(annotation.get("answer_facts")):
        return "draft"
    if "target_urls" in annotation_types and not normalize_text_list(annotation.get("urls")):
        return "draft"
    if "defer_framework" in annotation_types and not normalize_text_list(annotation.get("answer_points")):
        return "draft"
    if "operation_key_points" in annotation_types and not normalize_page_states(annotation.get("page_states")):
        return "draft"
    return "done"


def normalize_annotation(task_id: str, value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    annotation_types = normalize_annotation_types(value.get("annotation_types") or value.get("types"))
    annotation_type = normalize_annotation_type(value.get("annotation_type"))
    if not annotation_types and annotation_type:
        annotation_types = [annotation_type]
    if "UA" in annotation_types:
        annotation_types = ["UA"]
    answer_side = [item for item in annotation_types if item in ANSWER_SIDE_TYPES]
    if len(answer_side) > 1:
        raise ValueError("1/2/3 can only choose one")
    for item in annotation_types:
        if item not in VALID_ANNOTATION_TYPES:
            raise ValueError(f"invalid annotation type: {item}")

    answer_facts = normalize_text_list(value.get("answer_facts") or value.get("reference_answers"))
    urls = normalize_text_list(value.get("urls") or value.get("target_urls"))
    answer_points = normalize_text_list(value.get("answer_points") or value.get("answer_key_points"))
    page_states = normalize_page_states(value.get("page_states"))
    notes = str(value.get("notes") or "").strip()
    reason = str(value.get("reason") or value.get("defer_reason") or "").strip()
    task_revision = normalize_task_revision(value.get("task_revision"))

    if not annotation_types and not any([answer_facts, urls, answer_points, page_states, notes, reason, task_revision["enabled"]]):
        return None

    now = datetime.now().astimezone().isoformat(timespec="seconds")
    return {
        "task_id": task_id,
        "annotation_types": annotation_types,
        "types": public_types(annotation_types),
        "answer_facts": answer_facts,
        "urls": urls,
        "answer_points": answer_points,
        "page_states": page_states,
        "notes": notes,
        "reason": reason if annotation_types == ["UA"] else reason,
        "task_revision": task_revision,
        "updated_at": str(value.get("updated_at") or now),
    }


class AnnotationRepository:
    def __init__(self, tasks_path: Path, annotations_path: Path) -> None:
        self.tasks_path = tasks_path.resolve()
        self.annotations_path = annotations_path.resolve()
        self.jsonl_annotations_path = self.annotations_path.with_suffix(".jsonl")
        self.tasks = read_jsonl(self.tasks_path)
        self.task_map = {str(item.get("task_id")): item for item in self.tasks if isinstance(item.get("task_id"), str)}
        self.task_order = [str(item.get("task_id")) for item in self.tasks if isinstance(item.get("task_id"), str)]
        self.annotations: dict[str, dict[str, Any]] = {}
        self.load_annotations()

    def load_annotations(self) -> None:
        raw = read_json(self.annotations_path, [])
        items = raw.values() if isinstance(raw, dict) else raw
        if not isinstance(items, list) and not isinstance(raw, dict):
            items = []
        data: dict[str, dict[str, Any]] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            task_id = item.get("task_id")
            if not isinstance(task_id, str) or task_id not in self.task_map:
                continue
            try:
                normalized = normalize_annotation(task_id, item)
            except ValueError:
                continue
            if normalized:
                data[task_id] = normalized
        self.annotations = data

    def persist(self) -> None:
        rows = [self.annotations[task_id] for task_id in self.task_order if task_id in self.annotations]
        rows.extend(item for task_id, item in sorted(self.annotations.items()) if task_id not in self.task_map)
        atomic_write_text(self.annotations_path, json.dumps(rows, ensure_ascii=False, indent=2) + "\n")
        jsonl_text = "".join(json.dumps(row, ensure_ascii=False, sort_keys=False) + "\n" for row in rows)
        atomic_write_text(self.jsonl_annotations_path, jsonl_text)

    def get_annotation(self, task_id: str) -> dict[str, Any] | None:
        item = self.annotations.get(task_id)
        return dict(item) if item else None

    def set_annotation(self, task_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        if task_id not in self.task_map:
            raise KeyError(task_id)
        payload = dict(payload)
        payload["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        annotation = normalize_annotation(task_id, payload)
        if annotation is None:
            self.annotations.pop(task_id, None)
            self.persist()
            return None
        self.annotations[task_id] = annotation
        self.persist()
        return dict(annotation)

    def task_payload(self, task_id: str) -> dict[str, Any]:
        task = self.task_map.get(task_id)
        if task is None:
            raise KeyError(task_id)
        annotation = self.get_annotation(task_id)
        revision = normalize_task_revision((annotation or {}).get("task_revision"))
        effective_question = revision["question"] if revision["enabled"] and revision["question"] else task.get("question", "")
        effective_web = revision["web"] if revision["enabled"] and revision["web"] else task.get("web", "")
        effective_domain = revision["domain"] if revision["enabled"] and revision["domain"] else task.get("domain", "")
        return {
            "task": task,
            "annotation": annotation or empty_annotation(task_id),
            "status": annotation_status(annotation),
            "effective_task": {
                "task_id": task_id,
                "question": effective_question,
                "web": effective_web,
                "domain": effective_domain,
            },
        }

    def index_payload(self, page: int, page_size: int, status: str, query: str, dataset: str) -> dict[str, Any]:
        query_norm = query.strip().lower()
        dataset_norm = dataset.strip()
        status_norm = status.strip().lower()
        if status_norm not in {"all", "todo", "draft", "done"}:
            status_norm = "all"

        datasets = sorted({str(item.get("dataset") or "Unknown") for item in self.tasks})
        rows: list[dict[str, Any]] = []
        counts = {"todo": 0, "draft": 0, "done": 0}
        for task in self.tasks:
            task_id = str(task.get("task_id") or "")
            if not task_id:
                continue
            annotation = self.annotations.get(task_id)
            row_status = annotation_status(annotation)
            counts[row_status] = counts.get(row_status, 0) + 1
            if dataset_norm and dataset_norm != "all" and str(task.get("dataset") or "Unknown") != dataset_norm:
                continue
            revision = normalize_task_revision((annotation or {}).get("task_revision"))
            searchable = "\n".join(
                [
                    task_id,
                    str(task.get("question") or ""),
                    str(task.get("web") or ""),
                    str(task.get("domain") or ""),
                    str(task.get("dataset") or ""),
                    revision.get("question", ""),
                    revision.get("web", ""),
                ]
            ).lower()
            if query_norm and query_norm not in searchable:
                continue
            if status_norm != "all" and row_status != status_norm:
                continue
            annotation_types = normalize_annotation_types((annotation or {}).get("annotation_types") or (annotation or {}).get("types"))
            rows.append(
                {
                    "task_id": task_id,
                    "dataset": task.get("dataset", ""),
                    "domain": task.get("domain", ""),
                    "web": task.get("web", ""),
                    "question": task.get("question", ""),
                    "status": row_status,
                    "annotation_types": annotation_types,
                    "annotation_type_label": " + ".join(TYPE_LABELS.get(item, item) for item in annotation_types),
                    "has_task_revision": bool(revision.get("enabled")),
                    "updated_at": (annotation or {}).get("updated_at", ""),
                }
            )

        total_filtered = len(rows)
        page_size = page_size if page_size > 0 else 20
        page_count = max(1, (total_filtered + page_size - 1) // page_size)
        page = min(max(page, 1), page_count)
        start = (page - 1) * page_size
        end = start + page_size
        return {
            "task_count": len(self.tasks),
            "filtered_count": total_filtered,
            "page": page,
            "page_size": page_size,
            "page_count": page_count,
            "status_counts": counts,
            "datasets": datasets,
            "tasks_path": str(self.tasks_path),
            "annotations_path": str(self.annotations_path),
            "annotations_jsonl_path": str(self.jsonl_annotations_path),
            "tasks": rows[start:end],
        }


def empty_annotation(task_id: str) -> dict[str, Any]:
    return {
        "task_id": task_id,
        "annotation_types": [],
        "types": [],
        "answer_facts": [],
        "urls": [],
        "answer_points": [],
        "page_states": [],
        "notes": "",
        "reason": "",
        "task_revision": normalize_task_revision({}),
        "updated_at": "",
    }


REPOSITORY: AnnotationRepository | None = None


class Handler(BaseHTTPRequestHandler):
    server_version = "AnnotationUIServer/1.0"

    def _send_json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, content_type: str | None = None) -> None:
        if not path.exists() or not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "file not found")
            return
        body = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type or mimetypes.guess_type(str(path))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> Any:
        raw_length = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_length)
        except Exception:
            length = 0
        body = self.rfile.read(length) if length else b""
        return json.loads(body.decode("utf-8")) if body else None

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        route = posixpath.normpath(parsed.path)
        params = urllib.parse.parse_qs(parsed.query)
        try:
            if route == "/":
                self._send_file(INDEX_HTML, "text/html; charset=utf-8")
                return
            if route.startswith("/static/"):
                rel = route.removeprefix("/static/").lstrip("/")
                target = (STATIC_ROOT / rel).resolve()
                if not str(target).startswith(str(STATIC_ROOT.resolve())):
                    self.send_error(HTTPStatus.FORBIDDEN, "forbidden")
                    return
                self._send_file(target)
                return
            if route == "/docs/ANNOTATION_INSTRUCTIONS.md":
                self._send_file(PACKAGE_ROOT / "docs" / "ANNOTATION_INSTRUCTIONS.md", "text/markdown; charset=utf-8")
                return
            if route == "/docs/ANNOTATION_QUICK_GUIDE.md":
                self._send_file(PACKAGE_ROOT / "docs" / "ANNOTATION_QUICK_GUIDE.md", "text/markdown; charset=utf-8")
                return
            if REPOSITORY is None:
                self.send_error(HTTPStatus.SERVICE_UNAVAILABLE, "repository not initialized")
                return
            if route == "/api/index":
                page = int(params.get("page", ["1"])[0] or "1")
                page_size = int(params.get("page_size", ["20"])[0] or "20")
                status = params.get("status", ["all"])[0]
                query = params.get("query", [""])[0]
                dataset = params.get("dataset", ["all"])[0]
                self._send_json(REPOSITORY.index_payload(page=page, page_size=page_size, status=status, query=query, dataset=dataset))
                return
            if route == "/api/task":
                task_id = params.get("id", [""])[0]
                if not task_id:
                    self._send_json({"error": "missing task id"}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json(REPOSITORY.task_payload(task_id))
                return
            self.send_error(HTTPStatus.NOT_FOUND, "not found")
        except KeyError:
            self._send_json({"error": "task not found"}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        route = posixpath.normpath(parsed.path)
        try:
            if route != "/api/save":
                self.send_error(HTTPStatus.NOT_FOUND, "not found")
                return
            if REPOSITORY is None:
                self.send_error(HTTPStatus.SERVICE_UNAVAILABLE, "repository not initialized")
                return
            payload = self._read_json()
            if not isinstance(payload, dict):
                self._send_json({"error": "invalid json body"}, HTTPStatus.BAD_REQUEST)
                return
            task_id = payload.get("task_id")
            if not isinstance(task_id, str) or not task_id:
                self._send_json({"error": "missing task_id"}, HTTPStatus.BAD_REQUEST)
                return
            annotation = REPOSITORY.set_annotation(task_id, payload)
            self._send_json({"ok": True, "task_id": task_id, "annotation": annotation or empty_annotation(task_id)})
        except KeyError:
            self._send_json({"error": "task not found"}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def log_message(self, fmt: str, *args: Any) -> None:
        return


def main() -> None:
    global REPOSITORY
    parser = argparse.ArgumentParser(description="Standalone web task annotation UI")
    parser.add_argument("--host", default="127.0.0.1", help="Use 0.0.0.0 when annotators access from another machine.")
    parser.add_argument("--port", type=int, default=8782)
    parser.add_argument("--tasks", type=Path, default=DEFAULT_TASKS_PATH)
    parser.add_argument("--annotations", type=Path, default=DEFAULT_ANNOTATIONS_PATH)
    args = parser.parse_args()

    REPOSITORY = AnnotationRepository(args.tasks, args.annotations)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Annotation UI serving {len(REPOSITORY.tasks)} tasks at http://{args.host}:{args.port}", flush=True)
    print(f"Annotations: {REPOSITORY.annotations_path}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
