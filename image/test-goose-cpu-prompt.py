#!/usr/bin/env python3
"""CPU prompt option keeps the same Goose tool and completion boundary; no sockets."""
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'integrations/laya'))
from asistan import goose_provider as provider


class Prompt(unittest.TestCase):
    def run_step(self, compact, message):
        handler = object.__new__(provider.Handler)
        handler.server = SimpleNamespace(active=None)
        job = SimpleNamespace(tools={'ekran_gorevi':{'type':'object','additionalProperties':False}}, hands=True,
            text='Observe the visible screen', sent=[], steps=0, turns=1, max_steps=12, max_turns=16,
            port=8021, remaining=lambda:60, finished=False, error=None)
        req = dict(tools=[dict(function=dict(name='eller__ekran_gorevi'))], messages=[])
        self.body = None
        outer = self
        class Connection:
            def __init__(self,*args,**kwargs): pass
            def request(self, method, path, body, headers): outer.body = json.loads(body)
            def getresponse(self):
                return SimpleNamespace(status=200, read=lambda _:json.dumps(dict(choices=[dict(message=message,finish_reason='stop')])).encode())
            def close(self): pass
        with patch.dict(provider.os.environ, LAYA_GOOSE_COMPACT='1' if compact else '0'), patch.object(provider.http.client,'HTTPConnection',Connection):
            result = handler.step(req, job)
        return result, job

    def test_compact_is_opt_in_and_keeps_completion_receipt_gate(self):
        for compact, limit in [(False,1024),(True,256)]:
            result, job = self.run_step(compact,dict(content='BITTI'))
            self.assertEqual(self.body['max_tokens'],limit)
            self.assertEqual(result['content'],'YOK')
            self.assertFalse(job.finished)
            self.assertFalse(self.body['parallel_tool_calls'])
            self.assertEqual(self.body['tools'][0]['function']['name'],'eller__ekran_gorevi')
            if compact:self.assertFalse(self.body['chat_template_kwargs']['enable_thinking'])

    def test_compact_cannot_add_a_tool(self):
        with self.assertRaises(ValueError):
            self.run_step(True,dict(tool_calls=[dict(function=dict(name='exec',arguments='{}'))]))


if __name__ == '__main__':unittest.main()
