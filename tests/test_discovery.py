import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from mcp.types import Root, ListRootsResult
import lai


class DiscoveryTests(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name)
        self.repo=self.base/'example repo'
        (self.repo/'.git').mkdir(parents=True)
        self.projects={'registered_alias':{'path':str(self.repo)}}
        self.enterContext(patch.dict(lai.CFG,projects=self.projects))
        self.enterContext(patch.object(lai,'refresh_settings'))
        self.ctx=Mock()
        self.session=self.ctx.session
        self.session.client_params.capabilities.roots=None
        self.session.list_roots=AsyncMock()

    async def test_cwd_subfolder_and_alias(self):
        child=self.repo/'src'
        child.mkdir()
        with patch.object(Path,'cwd',return_value=child):
            result=await lai.client_options(self.ctx)
        self.assertEqual(result['current_project'],'registered_alias')
        self.assertEqual(result['workspace']['source'],'cwd')
        self.session.list_roots.assert_not_called()
        self.assertNotIn('current_project',lai.options())

    async def test_roots_take_precedence_and_refresh(self):
        self.session.client_params.capabilities.roots=Mock()
        nested=self.repo/'example repo'
        nested.mkdir()
        (nested/'.git').touch()
        root=Root(uri=nested.as_uri())
        self.session.list_roots.return_value=ListRootsResult(roots=[root])
        with patch.object(Path,'cwd',return_value=self.repo):
            result=await lai.client_options(self.ctx)
            self.assertIsNone(result['current_project'])
            self.assertEqual(result['workspace']['status'],'unregistered')
            self.assertEqual(list(self.projects),['registered_alias'])
            self.projects['new']={'path':str(nested)}
            self.assertEqual((await lai.client_options(self.ctx))['current_project'],'new')
            self.session.list_roots.return_value=ListRootsResult(roots=[Root(uri=self.repo.as_uri())])
            self.assertEqual((await lai.client_options(self.ctx))['current_project'],'registered_alias')

    async def test_uncertain_roots_never_guess(self):
        self.session.client_params.capabilities.roots=Mock()
        root=Root(uri=self.repo.as_uri())
        with patch.object(Path,'cwd',return_value=self.repo):
            for roots in ([],[root,root],[Root(uri='file://remote/share')]):
                self.session.list_roots.return_value=ListRootsResult(roots=roots)
                self.assertIsNone((await lai.client_options(self.ctx))['current_project'])
            self.session.list_roots.side_effect=TimeoutError
            self.assertIsNone((await lai.client_options(self.ctx))['current_project'])
        self.projects['duplicate']=self.projects['registered_alias']
        self.assertEqual(lai.detect_workspace(self.repo)['status'],'ambiguous')
        self.assertEqual(lai.detect_workspace(self.base)['status'],'no_git_root')
