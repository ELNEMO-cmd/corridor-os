#!/usr/bin/env python3
"""CPU adapter contract tests, no model weights or running desktop required."""
import base64
import importlib.util
import io
import sys
from pathlib import Path
import unittest
from types import SimpleNamespace
from PIL import Image

ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('vev_server', ROOT/'vev-cpu-server.py')
server = importlib.util.module_from_spec(spec); spec.loader.exec_module(server)


class Decision(unittest.TestCase):
    def request(self, mode='act', receipt=False):
        buf=io.BytesIO(); Image.new('RGB',(1800,1000)).save(buf,format='PNG')
        return dict(state={'task':'Choose a visible control', 'screen':{'image':{'url':
            'data:image/png;base64,'+base64.b64encode(buf.getvalue()).decode()}}}, mode=mode,can_finish=receipt)

    def engine(self, winner):
        class Engine:
            def run(_, state, questions):
                self.criteria=questions['action']['criteria']
                return SimpleNamespace(answers={'action':{'probabilities':{
                    k: float(k==winner) for k in self.criteria}}},input_tokens=5,output_tokens=1)
        return Engine()

    def ocr(self,*args):
        return [dict(id='target_0',text='Ledger',box=[1200,700,1400,800])]

    def test_home_accepts_vev_with_approval_defaults(self):
        sys.path.insert(0,str(ROOT/'mkosi.extra/usr/lib/corridor'))
        import home_freefall
        config=home_freefall.configuration({'freefall':{'enabled':True,'profile':'vev'}})
        self.assertEqual(config.profile,'vev')
        self.assertTrue(config.confirm_screen)

    def test_named_target_excludes_unrelated_ocr(self):
        req = self.request()
        req['state']['task'] = 'Click the Invoice button. If unavailable, do not click.'
        result = server.choose(self.engine('absent'), req, self.ocr)
        self.assertNotIn('target_0', self.criteria)
        self.assertTrue(result['command'].startswith('say '))
        req['state']['task'] = 'Click the Ledger button.'
        result = server.choose(self.engine('target_0'), req, self.ocr)
        self.assertEqual(result['command'], 'click 1300 750')

    def test_home_defaults_to_hybrid(self):
        sys.path.insert(0,str(ROOT/'mkosi.extra/usr/lib/corridor'))
        import home_freefall
        config = home_freefall.configuration({'freefall':{'enabled':True}})
        self.assertEqual(config.profile,'hibrit')
        self.assertTrue(config.confirm_screen)

    def test_pixel_coordinates_not_normalized(self):
        r=server.choose(self.engine('target_0'),self.request(),self.ocr)
        self.assertEqual(r['command'],'click 1300 750')
        self.assertNotIn('done',self.criteria)

    def test_observe_never_offers_click(self):
        r=server.choose(self.engine('done'),self.request('observe'),self.ocr)
        self.assertEqual(set(self.criteria),{'done','absent'})
        self.assertTrue(r['command'].startswith('done '))

    def test_receipt_allows_completion(self):
        server.choose(self.engine('done'),self.request(receipt=True),self.ocr)
        self.assertIn('done',self.criteria)

    def test_invalid_probability_distribution_rejected(self):
        with self.assertRaises(ValueError):
            server.choose(self.engine('unknown'),self.request(),self.ocr)

    def test_network_image_refused(self):
        req=self.request(); req['state']['screen']['image']['url']='https://example.com/image'
        with self.assertRaises(ValueError):server.choose(self.engine('absent'),req,self.ocr)

    def test_missing_target_can_abstain(self):
        r=server.choose(self.engine('absent'),self.request(),lambda *args:[])
        self.assertTrue(r['command'].startswith('say '))


if __name__ == '__main__':unittest.main()
