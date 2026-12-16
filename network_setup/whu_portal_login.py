"""One-shot WHU-WLAN captive-portal login from the K230."""

from http.cookiejar import CookieJar
from urllib.parse import quote, urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener
import json
import getpass
import os
import re
import sys
import time


user = os.environ.pop('WHU_USER', '')
password = os.environ.pop('WHU_PASS', '')

opener = build_opener(HTTPCookieProcessor(CookieJar()))
headers = {'User-Agent': 'Mozilla/5.0'}
with opener.open(Request('http://neverssl.com/', headers=headers), timeout=15) as response:
    capture = response.read().decode('utf-8', errors='replace')
match = re.search(r"location\.href='([^']+)'", capture)
if not match:
    print('No captive redirect; checking external HTTP and portal status.')
    print('External HTTP status:', response.status)
    with opener.open(Request('https://example.com/', headers=headers), timeout=10) as check:
        print('External HTTPS status:', check.status)
    sys.exit(0)

user = user or input('Campus account: ')
password = password or getpass.getpass('Campus password: ')
if not user or not password:
    raise SystemExit('Account and password are required')

portal_url = match.group(1)
query = urlsplit(portal_url).query
with opener.open(Request(portal_url, headers=headers), timeout=15) as response:
    if response.status != 200:
        raise SystemExit('Portal page did not load')
    response.read()

base = 'http://portal.whu.edu.cn:8080/eportal/InterFace.do?method='


def call(method, fields):
    body = '&'.join(f'{key}={value}' for key, value in fields.items()).encode('ascii')
    request = Request(base + method, data=body, headers={
        'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
        'Referer': portal_url,
        'User-Agent': 'Mozilla/5.0',
    })
    with opener.open(request, timeout=15) as response:
        if response.status != 200:
            raise RuntimeError(f'Portal {method} returned HTTP {response.status}')
        return json.loads(response.read().decode('utf-8', errors='replace'))


page = call('pageInfo', {'queryString': quote(query, safe='')})
if page.get('passwordEncrypt') != 'false' or page.get('validCodeUrl'):
    raise SystemExit('Portal now requires encrypted password or CAPTCHA; no login sent')

services = call('getServices', {'queryString': quote(query, safe='')})
if "value='Internet'" not in services.get('defaultService', ''):
    raise SystemExit('Expected Internet service is unavailable; no login sent')

online = call('getOnlineUserInfo', {'userIndex': ''})
if online.get('result') == 'success' and online.get('userIndex'):
    print('ALREADY ONLINE:', online.get('userIndex'))
    sys.exit(0)

# The page's JavaScript applies encodeURIComponent twice to all strings.
# urlencode-style form parsing on the server consumes the outer layer.
payload = {
    'userId': quote(quote(user, safe=''), safe=''),
    'password': quote(quote(password, safe=''), safe=''),
    'service': quote(quote('Internet', safe=''), safe=''),
    'queryString': quote(quote(query, safe=''), safe=''),
    'operatorPwd': '',
    'operatorUserId': '',
    'validcode': '',
    'passwordEncrypt': 'false',
}
result = call('login', payload)
print('LOGIN RESULT:', result.get('result'))
print('LOGIN MESSAGE:', result.get('message'))
if result.get('result') != 'success':
    sys.exit(2)

for attempt in range(3):
    time.sleep(3)
    online = call('getOnlineUserInfo', {'userIndex': ''})
    print('ONLINE RESULT:', online.get('result'))
    try:
        with opener.open(Request('https://example.com/', headers=headers), timeout=8) as check:
            print('EXTERNAL HTTPS STATUS:', check.status)
            break
    except Exception as exc:
        print('HTTPS verification pending:', type(exc).__name__)
