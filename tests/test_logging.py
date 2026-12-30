"""Credential safety, JSON integrity and unexpected HTTP failure correlation."""

import copy
import io
import json
import logging
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from backend.api.server import make_app
from backend.infrastructure.database import Store
from backend.logging_setup import (DATE_FORMAT, TEXT_FORMAT, JsonFormatter, TextFormatter,
                                   censor, event, trace, trace_id)
from backend.runtime_logs import read_logs
from tests.test_workbench import FixtureModels, PASSWORD


class LogSafetyTests(unittest.TestCase):
    def capture(self, formatter, operation):
        stream = io.StringIO()
        logger = logging.Logger('procurement.test', logging.DEBUG)
        handler = logging.StreamHandler(stream)
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        with trace('logging-regression'):
            operation(logger)
        handler.close()
        return stream.getvalue()

    def formatters(self):
        return (JsonFormatter(), TextFormatter(TEXT_FORMAT, DATE_FORMAT))

    def test_nested_sensitive_fields_are_scrubbed_before_rendering_without_mutation(self):
        fields = {'password': 'CANARY_PASSWORD', 'payload': [
            {'headers': {'Authorization': 'Bearer CANARY_AUTH', 'Cookie': 'a=CANARY_COOKIE; b=CANARY_COOKIE2'}},
            {'apiKey': 'CANARY_API', 'access_token': 'CANARY_ACCESS', 'refreshToken': 'CANARY_REFRESH',
             'password_with_spaces': 'first CANARY_SPACED', 'client_secret': 'CANARY_SECRET'}],
            'status': 503, 'tokens': 42, 'token_usage': 5, 'prompt_tokens': 12}
        original = copy.deepcopy(fields)
        for formatter in self.formatters():
            with self.subTest(format=type(formatter).__name__):
                output = self.capture(formatter, lambda log: event(log, 'kb.test', logging.ERROR, **fields))
                self.assertNotIn('CANARY_', output)
                self.assertEqual(fields, original)
                if isinstance(formatter, JsonFormatter):
                    parsed = json.loads(output)
                    self.assertEqual(parsed['password'], '***')
                    self.assertEqual(parsed['payload'][0]['headers']['Authorization'], '***')
                    self.assertEqual((parsed['status'], parsed['tokens'], parsed['token_usage'], parsed['prompt_tokens']),
                                     (503, 42, 5, 12))

    def test_plain_messages_cover_spaces_quotes_headers_and_padded_bearer_tokens(self):
        messages = [
            'password="first CANARY_SPACE last" code=failed',
            "password='first CANARY_SINGLE last' code=failed",
            'password="first \\"quoted\\" CANARY_ESCAPED" code=failed',
            'password=first CANARY_UNQUOTED last',
            'Authorization: Bearer CANARY_PADDED==',
            'authorization=Bearer CANARY_BEARER',
            'Cookie: sid=CANARY_COOKIE; other=CANARY_SECOND',
            'X-API-Key: CANARY_API',
            'refresh_token=CANARY_REFRESH',
        ]
        for formatter in self.formatters():
            for message in messages:
                with self.subTest(format=type(formatter).__name__, message=message):
                    output = self.capture(formatter, lambda log: log.error(message))
                    self.assertNotIn('CANARY_', output)
                    if isinstance(formatter, JsonFormatter):
                        self.assertEqual(json.loads(output)['trace_id'], 'logging-regression')

    def test_exception_stack_and_extra_fields_are_scrubbed(self):
        def crash(log):
            try:
                raise RuntimeError('Authorization: Bearer CANARY_EXCEPTION==')
            except RuntimeError:
                log.exception('synthetic crash', extra={'context': {'secret': 'CANARY_EXTRA'}})
        for formatter in self.formatters():
            with self.subTest(format=type(formatter).__name__):
                output = self.capture(formatter, crash)
                self.assertNotIn('CANARY_', output)
                self.assertIn('Traceback', output)
                if isinstance(formatter, JsonFormatter):
                    parsed = json.loads(output)
                    self.assertIn('RuntimeError', parsed['exc'])
                    self.assertEqual(parsed['context']['secret'], '***')

    def test_existing_json_log_remains_parseable_and_filterable_after_read_scrubbing(self):
        payload = {'ts': '2026-12-10 10:00:01', 'level': 'ERROR', 'logger': 'procurement.api',
                   'trace_id': 'legacy-trace', 'event': 'http.request', 'status': 500,
                   'msg': 'password="CANARY_LEGACY" failed',
                   'headers': {'Authorization': 'Bearer CANARY_AUTH==', 'Cookie': 'a=CANARY_COOKIE; b=CANARY_SECOND'},
                   'exc': 'RuntimeError: password="first CANARY_EXCEPTION"'}
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, 'app.log').write_text(json.dumps(payload) + '\n', encoding='utf-8')
            result = read_logs(directory=folder, level='ERROR', domain='http', trace='legacy-trace')
        self.assertEqual(result['matched'], 1)
        row = result['lines'][0]
        self.assertNotIn('CANARY_', json.dumps(row))
        self.assertEqual(json.loads(row['raw'])['status'], 500)
        self.assertEqual(row['fields']['headers']['Authorization'], '***')

    def test_existing_text_log_keeps_trace_and_exception_continuations(self):
        content = ('2026-12-10 10:00:01 ERROR procurement.agent [legacy-text] agent.node_failed code=NODE_INTERNAL\n'
                   'Traceback (most recent call last):\nRuntimeError: Cookie: sid=CANARY_ONE; other=CANARY_TWO\n')
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, 'app.log').write_text(content, encoding='utf-8')
            rows = read_logs(directory=folder, level='ERROR', trace='legacy-text')['lines']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['fields']['code'], 'NODE_INTERNAL')
        self.assertIn('Traceback', '\n'.join(rows[0]['detail']))
        self.assertNotIn('CANARY_', json.dumps(rows))

    def test_repeated_censoring_is_idempotent_and_keeps_unicode_and_escaping(self):
        raw = json.dumps({'msg': 'password="CANARY_REPEAT" 中文路径 C:\\临时\\文件',
                          'filename': '测试"资料.md', 'name': '背景调查', 'stage': 1}, ensure_ascii=False)
        once = censor(raw)
        self.assertEqual(censor(once), once)
        self.assertNotIn('CANARY_', once)
        parsed = json.loads(once)
        self.assertEqual(parsed['filename'], '测试"资料.md')
        self.assertEqual((parsed['name'], parsed['stage']), ('背景调查', 1))
        self.assertIn('中文路径', parsed['msg'])


class UnexpectedHttpFailureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        store = Store(self.temp.name)
        store.add_account('logadmin', 'log-org', 'admin', '日志测试管理员', PASSWORD)
        store.db.close()
        self.client = TestClient(make_app(self.temp.name, FixtureModels, start_worker=False))
        self.client.__enter__()
        self.addCleanup(lambda: self.client.__exit__(None, None, None))
        self.assertEqual(self.client.post('/api/login', json={'account': 'logadmin', 'password': PASSWORD}).status_code, 200)

    def failure(self, supplied_id):
        with mock.patch.object(self.client.app.state.core, 'dashboard', side_effect=RuntimeError('SYNTHETIC_HTTP_FAILURE')):
            with self.assertLogs('procurement.api', logging.ERROR) as captured:
                response = self.client.get('/api/workbench', headers={'X-Request-Id': supplied_id})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()['code'], 'INTERNAL_ERROR')
        self.assertNotIn('SYNTHETIC_HTTP_FAILURE', response.text)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
        self.assertIn('Content-Security-Policy', response.headers)
        errors = [record for record in captured.records if getattr(record, 'event', '') == 'http.request']
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].fields['status'], 500)
        stack = next(record for record in captured.records if record.exc_info)
        # assertLogs doesn't format with TraceFilter; its captured context is
        # exercised through JSON formatting in the isolated fault-injection run.
        self.assertIn('SYNTHETIC_HTTP_FAILURE', str(stack.exc_info[1]))
        self.assertEqual(trace_id(), '-')
        self.assertEqual(self.client.get('/api/health').status_code, 200)
        return response

    def test_unexpected_500_returns_supplied_request_id_and_safe_response(self):
        response = self.failure('http-failure-regression')
        self.assertEqual(response.headers['X-Request-Id'], 'http-failure-regression')

    def test_invalid_request_id_is_replaced_even_when_request_crashes(self):
        response = self.failure('invalid request id')
        self.assertTrue(re.fullmatch(r'[0-9a-f]{12}', response.headers['X-Request-Id']))
