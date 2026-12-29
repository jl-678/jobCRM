from pathlib import Path
from zipfile import ZipFile, BadZipFile
from xml.etree import ElementTree
from xml.parsers import expat
import zlib

from django.core.exceptions import ValidationError

MAX_DOCUMENT_SIZE = 20 * 1024 * 1024


def parse_document_xml(content):
    # DTDs are unnecessary in OOXML. Reject them at the parser level so UTF-16
    # and other XML encodings cannot bypass a byte-pattern check.
    parser = expat.ParserCreate()
    def reject(*args):
        raise ValueError('DTD/entity declarations are unsupported.')
    parser.StartDoctypeDeclHandler = reject
    parser.EntityDeclHandler = reject
    parser.Parse(content, True)
    return ElementTree.fromstring(content)


def validate_document(upload):
    if upload.size == 0 or upload.size > MAX_DOCUMENT_SIZE:
        raise ValidationError('Choose a nonempty file no larger than 20 MB.')
    suffix = Path(upload.name).suffix.lower()
    if suffix not in {'.pdf', '.docx', '.txt'}:
        raise ValidationError('Supported formats are PDF, DOCX, and TXT.')
    try:
        upload.seek(0)
        if suffix == '.pdf':
            if not upload.read(8).startswith(b'%PDF-'):
                raise ValueError()
            upload.seek(max(0, upload.size - 1024))
            if b'%%EOF' not in upload.read():
                raise ValueError()
        elif suffix == '.txt':
            content = upload.read().decode('utf-8-sig')
            if any(ord(c) < 32 and c not in '\n\r\t' for c in content):
                raise ValueError()
        else:
            with ZipFile(upload) as archive:
                if len(archive.infolist()) > 2000 or sum(i.file_size for i in archive.infolist()) > 100 * 1024 * 1024:
                    raise ValueError()
                for name in ('[Content_Types].xml', 'word/document.xml'):
                    if archive.getinfo(name).file_size > 10 * 1024 * 1024:
                        raise ValueError()
                    content = archive.read(name)
                    root = parse_document_xml(content)
                    if name == '[Content_Types].xml' and not any(node.get('PartName') == '/word/document.xml' and node.get('ContentType') == 'application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml' for node in root):
                        raise ValueError()
                    if name == 'word/document.xml' and root.tag != '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}document':
                        raise ValueError()
    except (ValueError, UnicodeError, BadZipFile, KeyError, RuntimeError, ElementTree.ParseError, NotImplementedError, expat.ExpatError, zlib.error, EOFError, OSError):
        raise ValidationError('The file content does not match a supported document format.') from None
    finally:
        upload.seek(0)
