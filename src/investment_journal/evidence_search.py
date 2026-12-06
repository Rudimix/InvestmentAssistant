"""Фрагменты и русскоязычный поиск FTS5 с ограничением эмитента и даты."""

from hashlib import sha256
import re
import unicodedata

from .evidence_ingestion import REPORT_DOCUMENT_KINDS, ingest_document
from .models import EvidenceChunk, EvidenceDocument

STOPWORDS = {"и", "в", "на", "по", "за", "с", "из", "для", "о", "об", "к", "от", "the", "of", "and"}
SUFFIXES = ("иями", "ями", "ами", "ого", "ему", "ому", "ыми", "ими", "ая", "яя", "ые", "ие", "ый", "ий", "ой", "ам", "ям", "ах", "ях", "ов", "ев", "а", "я", "ы", "и", "у", "ю", "е", "о", "ь")


def normalized_tokens(text: str) -> list[str]:
    """Нормализация ё/е и распространённых окончаний с поиском по префиксу."""
    words = re.findall(r"[a-zа-я0-9]+", unicodedata.normalize("NFKC", text).casefold().replace("ё", "е"))
    tokens = []
    for word in words:
        if word in STOPWORDS:
            continue
        if re.fullmatch(r"[а-я]+", word):
            for suffix in SUFFIXES:
                if word.endswith(suffix) and len(word)-len(suffix) >= 4:
                    word = word[:-len(suffix)]
                    break
        tokens.append(word)
    return tokens


def normalize_search_text(text: str) -> str:
    return " ".join(normalized_tokens(text))


def search_evidence(repo, query: str, instrument_ids: list[str], as_of, limit: int = 8) -> list[dict]:
    words = list(dict.fromkeys(normalized_tokens(query)))[:16]
    match = " AND ".join(f'"{word}"*' for word in words)
    return repo.search_evidence(match, sorted(set(instrument_ids)), as_of, limit)


def document_chunks(document: EvidenceDocument, size: int = 1200) -> list[EvidenceChunk]:
    if size < 100:
        raise ValueError("Размер фрагмента должен быть не меньше 100 символов")
    chunks = []
    text = document.content
    cursor = 0
    while cursor < len(text):
        end = min(cursor+size, len(text))
        boundary = text.rfind(" ", cursor+size//2, end)
        if end < len(text) and boundary > cursor:
            end = boundary
        content = text[cursor:end].strip()
        if content:
            identity = sha256(f"{document.id}:{document.version}:1:{cursor}:{end}".encode()).hexdigest()
            chunks.append(EvidenceChunk(identity, document.id, document.version, content, section=document.title))
        cursor = end
    return chunks


def index_document(repo, document: EvidenceDocument, binding_confirmed_at=None) -> EvidenceDocument:
    """Сохранить каноническую версию и индекс новостного текста."""
    document = ingest_document(repo, document, binding_confirmed_at)
    index_stored_document(repo, document)
    return document


def index_stored_document(repo, document: EvidenceDocument) -> None:
    """Построить производный индекс для уже сохранённой версии материала."""
    if repo.get_document(document.id, document.version) != document:
        raise ValueError("Версия исходного документа не сохранена")
    if document.kind in REPORT_DOCUMENT_KINDS:
        return
    for chunk in document_chunks(document):
        repo.save_evidence_chunk(chunk, normalize_search_text(chunk.content))
