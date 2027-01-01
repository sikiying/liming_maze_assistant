from concurrent.futures import ThreadPoolExecutor
import gc
import json
from pathlib import Path
import tempfile
import unittest

from account_tickets import AccountTicketStore, read_labyrinth_ticket_count


class TicketParsingTests(unittest.TestCase):
    def test_uses_stock_of_the_matching_item_and_adds_login_passports(self):
        load = dict(item_list=[
            dict(type=2, id=99012, stock=999),
            dict(type=4, id=99013, stock=888),
            dict(type=2, id=99013, count=1, received=2, stock=87),
        ], material_list=[], receive_labyrinth_passport_count=3)
        self.assertEqual(read_labyrinth_ticket_count(load), 90)
        # A fresh load replaces the old stock; daily passports are added once.
        load['receive_labyrinth_passport_count'] = 0
        self.assertEqual(read_labyrinth_ticket_count(load), 87)

    def test_material_inventory_strings_and_zero_stock(self):
        self.assertEqual(read_labyrinth_ticket_count(dict(item_list=[], material_list=[
            dict(type='2', id='99013', stock='12')], receive_labyrinth_passport_count='2')), 14)
        self.assertEqual(read_labyrinth_ticket_count(dict(item_list=[])), 0)
        self.assertEqual(read_labyrinth_ticket_count(dict(item_list=None, material_list=[])), 0)

    def test_missing_or_invalid_data_does_not_invent_a_zero_balance(self):
        for value in (None, {}, dict(user_info={'viewer_id': 123}), dict(item_list={}),
                      dict(item_list=[dict(type=2, id=99013, stock=True)]),
                      dict(item_list=[dict(type=2, id=99013, stock=-1)]),
                      dict(item_list=[dict(type=2, id=99013, count=6)]),
                      dict(item_list=[], receive_labyrinth_passport_count='invalid')):
            with self.subTest(value=value):
                self.assertIsNone(read_labyrinth_ticket_count(value))


class TicketPersistenceTests(unittest.TestCase):
    def test_survives_restart_and_isolates_username_server_and_login_method(self):
        with tempfile.TemporaryDirectory() as directory:
            store = AccountTicketStore(directory)
            account = dict(username='account-a', server_id='cn-bilibili', password='never-save-this')
            store.save(account, 96)
            restarted = AccountTicketStore(directory)
            self.assertEqual(restarted.count(account), 96)
            self.assertIsNone(restarted.count(dict(account, username='account-b')))
            channel = dict(account, server_id='cn-4399', login_method='password')
            self.assertIsNone(restarted.count(channel))
            store.save(channel, 0)
            self.assertEqual(restarted.count(channel), 0)
            self.assertIsNone(restarted.count(dict(channel, login_method='credentials')))
            for path in store.directory.glob('*.json'):
                text = path.read_text(encoding='utf-8')
                self.assertNotIn(account['password'], text)
                self.assertNotIn(account['username'], text)
                self.assertGreater(json.loads(text)['updatedAt'], 0)

    def test_parallel_accounts_keep_their_own_counts(self):
        gc.collect()
        with tempfile.TemporaryDirectory() as directory:
            accounts = [dict(username=f'account-{index}') for index in range(12)]
            def save(index):
                AccountTicketStore(directory).save(accounts[index], index)
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(save, range(len(accounts))))
            store = AccountTicketStore(directory)
            self.assertEqual([store.count(account) for account in accounts], list(range(12)))

    def test_unknown_corrupt_and_invalid_counts_remain_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            store = AccountTicketStore(directory)
            account = dict(username='account-a')
            self.assertIsNone(store.count(account))
            self.assertIsNone(store.count(None))
            for count in (True, -1, '7', None):
                with self.assertRaises(ValueError):
                    store.save(account, count)
            store.save(account, 5)
            next(Path(store.directory).glob('*.json')).write_text('broken', encoding='utf-8')
            self.assertIsNone(store.count(account))


if __name__ == '__main__':
    unittest.main()
