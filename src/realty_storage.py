"""Atomic replacement of manually enabled Orion XML exports."""
import json
import re
import uuid
from datetime import datetime, timezone
import xml.etree.ElementTree as ET

SOURCE = 'published/projects/orion/avito.xml'
JSON = 'application/json; charset=utf-8'


def refresh_xml(store, project, root, generate):
    pointer = root + "current.json"
    if project != 'orion':
        return {'state':'unsupported'}
    for _ in range(4):
        record = store.read(pointer)
        if not record:
            return {'state':'not_configured'}
        ptr = json.loads(record[0])
        if ptr.get('project') != project or not re.fullmatch(root + r'files/[a-f0-9-]{36}\.xml', ptr['xml_key']):
            raise ValueError('Invalid Realty pointer')
        if store.head(SOURCE) == ptr['source_etag'] and store.head(ptr['xml_key']):
            return {'state':'unchanged'}
        xml, etag = store.read(SOURCE)
        try:
            body, offers = generate(xml, ptr['settings'])
        except (ValueError, KeyError, ET.ParseError) as error:
            if store.head(SOURCE) != etag or store.head(pointer) != record[1]:
                continue
            store.write(root+'error.json', json.dumps({'revision':ptr['revision'], 'source_etag':etag,
                        'message':str(error)}).encode(), JSON)
            return {'state':'validation_error', 'message':str(error)}
        revision = str(uuid.uuid4())
        key = root + 'files/' + revision + '.xml'
        store.write(key, body, 'application/xml; charset=utf-8')
        updated = {**ptr, 'revision':revision, 'source_etag':etag, 'xml_key':key,
                   'previous_xml_key':ptr['xml_key'], 'offers':offers, 'generated_at':datetime.now(timezone.utc).isoformat()}
        if store.head(SOURCE) == etag and store.write(pointer, json.dumps(updated).encode(), JSON, if_match=record[1]):
            return {'state':'updated', 'offers':offers}
        store.delete(key)
    raise RuntimeError('Realty feed changed repeatedly during update')
