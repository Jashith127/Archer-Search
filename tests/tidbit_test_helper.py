import json
import re

import httpx


def loaded_search(client, *args, **kwargs):
    """Read both the document and detached tidbit response for server-side content assertions.

    Browser tests exercise actual mounting; this helper lets existing template assertions see the
    same final server markup without keeping the production document open.
    """
    response = client.get('/search', *args, **kwargs)
    key = re.search(r'data-tidbit-run="([^"]+)"', response.text)
    if not key:
        return response
    late = client.get('/api/tidbit/' + key.group(1))
    assert late.status_code == 200, late.text
    events = [json.loads(line) for line in late.text.splitlines() if line]
    complete = next((item for item in events if item['event'] == 'complete'), None)
    assert complete, events
    html = response.text
    if complete.get('snapshot'):
        html = re.sub(r'data-snapshot="[^"]*"', 'data-snapshot="' + complete['snapshot'] + '"', html, count=1)
    return httpx.Response(response.status_code, content=html + complete['html'], headers=response.headers,
                          request=response.request)
