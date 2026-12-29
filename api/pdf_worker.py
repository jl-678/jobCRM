"""Bounded PDF extraction subprocess. No Django setup, files, or external services."""
import io
import json
import logging
import sys

MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_PAGES = 100
MAX_TEXT_CHARS = 100_000
MAX_CONTENT_BYTES = 8 * 1024 * 1024
EXTRACTION_TIMEOUT = 15


class ExtractionFailure(Exception):
    pass


def extract(content):
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(content), strict=True)
    if reader.is_encrypted:
        raise ExtractionFailure('encrypted_pdf')
    if len(reader.pages) > MAX_PAGES:
        raise ExtractionFailure('extraction_limit')
    pages, total = [], 0
    for page in reader.pages:
        stream = page.get_contents()
        if stream is not None and len(stream.get_data()) > MAX_CONTENT_BYTES:
            raise ExtractionFailure('extraction_limit')
        text = page.extract_text(extraction_mode='layout').strip()
        total += len(text) + (2 if pages else 0)
        if total > MAX_TEXT_CHARS:
            raise ExtractionFailure('extraction_limit')
        pages.append(text)
    if not any(pages):
        raise ExtractionFailure('no_extractable_text')
    return {'text': '\n\n'.join(pages), 'page_count': len(pages),
        'empty_page_numbers': [index + 1 for index, text in enumerate(pages) if not text]}


def main():
    # Suppress parser diagnostics, which can include private document content.
    logging.disable(logging.CRITICAL)
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
    # Linux is the production container platform. macOS does not support this
    # address-space limit reliably; CPU and wall-clock limits still apply there.
    if sys.platform.startswith('linux'):
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
    try:
        content = sys.stdin.buffer.read(MAX_PDF_BYTES + 1)
        if len(content) > MAX_PDF_BYTES:
            raise ExtractionFailure('extraction_limit')
        result = extract(content)
    except ExtractionFailure as error:
        result = {'error': str(error)}
    except MemoryError:
        result = {'error': 'extraction_limit'}
    except Exception:
        result = {'error': 'invalid_pdf'}
    sys.stdout.write(json.dumps(result))


if __name__ == '__main__':
    main()
