import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.storage import storehub as store
from backend.api import actions


class UsageTest(unittest.TestCase):
    def test_allowlist_zero_counts_and_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp)
            with patch.multiple(store,BASE=base,DATA=base,DB=base/'fixture.sqlite'):
                store.setup()
                (base/'dist').mkdir()
                (base/'dist/usage.json').write_text(store.js({
                    'home':dict(label='首页',kind='页面'),
                    'run':dict(label='运行',kind='按钮'),
                    'other':dict(label='其它',kind='按钮')
                }),encoding='utf8')
                client=TestClient(actions.app,headers={'x-hub':actions.token})
                result=client.post('/api/usage',json={'rows':[
                    ['home','home','visit',1],['run','home','click',2],['run','home','fail',1],
                    ['raw input','home','click',1],['run','unknown','click',1],['run','home','click',-1]
                ]})
                self.assertEqual(result.json(),{'accepted':3})
                with store.connect() as c:
                    c.execute("insert into ui_usage values('2000-01-01','other','home','click',9)")
                report=client.get('/api/usage?days=7').json()
                items={i['id']:i for i in report['items']}
                home,run,other=(items[k] for k in ('home','run','other'))
                self.assertEqual((home['visit'],run['click'],run['fail'],other['click']),(1,2,1,0))
                self.assertEqual(run['contexts']['首页']['click'],2)
                self.assertEqual(client.get('/api/usage?days=0').status_code,422)
                self.assertEqual(client.get('/api/usage',headers={'x-agent-key':actions.agentkey}).status_code,403)
