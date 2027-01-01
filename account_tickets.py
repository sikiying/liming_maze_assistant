"""Read labyrinth passports and share the last count between account windows."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time

from game_servers import DEFAULT_SERVER, game_server, resolve_login_method
from runtime_support import atomic_json
from user_storage import user_data_directory


def nonnegative_ticket_count(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        number = int(value)
    except ValueError:
        return None
    return number if number >= 0 else None


def read_labyrinth_ticket_count(load):
    """Match autopcr's inventory stock plus receive_labyrinth_passport_count."""
    if not isinstance(load, dict) or not any(key in load for key in ('item_list', 'material_list')):
        return None
    count = 0
    for key in ('item_list', 'material_list'):
        items = load.get(key)
        if items is None:
            continue
        if not isinstance(items, list):
            return None
        for item in items:
            if (isinstance(item, dict) and nonnegative_ticket_count(item.get('type')) == 2
                    and nonnegative_ticket_count(item.get('id')) == 99013):
                count = nonnegative_ticket_count(item.get('stock'))
                if count is None:
                    return None
    received = load.get('receive_labyrinth_passport_count')
    received = 0 if received is None else nonnegative_ticket_count(received)
    return count + received if received is not None else None


def account_key(account):
    if not isinstance(account, dict) or not str(account.get('username') or '').strip():
        return None
    server = game_server(account.get('server_id', DEFAULT_SERVER))
    identity = [server.id, resolve_login_method(server.id, account.get('login_method')),
                str(account['username']).strip()]
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode('utf-8')).hexdigest()


class AccountTicketStore:
    def __init__(self, root=None):
        self.directory = Path(root if root is not None else user_data_directory()) / 'data' / 'account_tickets'

    def save(self, account, count):
        key = account_key(account)
        if key is None or isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError('账号或黎明界票数无效')
        snapshot = dict(accountKey=key, count=count, updatedAt=time.time())
        # Each identity has its own atomic file; parallel accounts never merge
        # or overwrite a shared read/modify/write dictionary.
        atomic_json(self.directory / (key + '.json'), snapshot)
        return snapshot

    def count(self, account):
        try:
            key = account_key(account)
            if key is None:
                return None
            snapshot = json.loads((self.directory / (key + '.json')).read_text(encoding='utf-8'))
            if not isinstance(snapshot, dict) or snapshot.get('accountKey') != key:
                return None
            return nonnegative_ticket_count(snapshot.get('count'))
        except (OSError, ValueError, TypeError):
            return None
