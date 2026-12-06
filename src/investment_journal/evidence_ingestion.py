"""Идентичность материалов, неизменяемые версии и исходная атрибуция каналов."""

from dataclasses import replace
from hashlib import sha256
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .models import EvidenceDocument, InstrumentEvent, data_json

TRACKING_PARAMETERS = {"fbclid", "gclid", "yclid", "_openstat", "mc_cid", "mc_eid"}
REPORT_DOCUMENT_KINDS = {"report_link", "report_content"}


def canonical_url(url: str, *, keep_fragment: bool = False) -> str:
    parts = urlsplit(url)
    if parts.scheme not in {"https", "http"} or not parts.hostname or parts.username or parts.password:
        raise ValueError("Требуется публичная ссылка HTTP или HTTPS")
    host = parts.hostname.lower().encode("idna").decode("ascii")
    if ":" in host:
        host = f"[{host}]"
    if parts.port and (parts.scheme, parts.port) not in {("http", 80), ("https", 443)}:
        host += f":{parts.port}"
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
             if not key.lower().startswith("utm_") and key.lower() not in TRACKING_PARAMETERS]
    return urlunsplit((parts.scheme.lower(), host, parts.path or "/", urlencode(sorted(query)), parts.fragment if keep_fragment else ""))


def ingest_document(repo, document: EvidenceDocument, binding_confirmed_at=None) -> EvidenceDocument:
    """Сохранять доступность новой версии со времени первого наблюдения её содержания.

    Дата публикации остаётся атрибуцией источника. Первое получение текущего
    текста само по себе не подтверждает доступность этой версии в прошлом.
    """
    url = canonical_url(document.url, keep_fragment=document.kind == "report_link")
    normalized = lambda text: " ".join(unicodedata.normalize("NFKC", text).split())
    material = {"title": normalized(document.title), "content": normalized(document.content),
                "kind": document.kind,
                "period": document.reporting_period, "published_at": document.published_at}
    if document.kind == "report_link":
        material["url"] = url
        material["content"] = ""
        material["report_date"] = document.report_date
        document = replace(document, content="")
    fingerprint = sha256(data_json(material).encode()).hexdigest()
    material.update(title=document.title, content=document.content)
    version = sha256(data_json(material).encode()).hexdigest()
    document = replace(document, id=sha256(url.encode()).hexdigest(), version=version)
    return repo.ingest_evidence(document, url, fingerprint, binding_confirmed_at)


def ingest_event(repo, event: InstrumentEvent, retrieved_at, bind=None) -> EvidenceDocument | None:
    """Хранить текст новости или исходную ссылку отчётности."""
    report = event.kind in REPORT_DOCUMENT_KINDS
    if not event.url or (not report and (event.kind != "news" or not event.content.strip())):
        return None
    document = EvidenceDocument(event.id, "", event.source, event.url, event.title,
                                "" if report else event.content, event.retrieved_at or retrieved_at, published_at=event.published_at,
                                instrument_ids=event.instrument_ids,
                                kind="report_link" if report else "news", reporting_period=event.period,
                                report_date=event.event_at if report else None)
    bound = bind(document) if bind else document
    added = set(bound.instrument_ids)-set(document.instrument_ids)
    if added and document.instrument_ids:
        ingest_document(repo, document)
    binding_at = max(document.retrieved_at, retrieved_at) if added else document.retrieved_at
    return ingest_document(repo, bound, binding_confirmed_at=binding_at)
