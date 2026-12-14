"""Exercise the stdio MCP transport with a real client."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))  # Import LAI modules when run from bench/.

import asyncio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import lai
import store


async def main():
    lai.demo()
    server = StdioServerParameters(command=sys.executable,args=[str(lai.ROOT/'lai.py')])
    async with stdio_client(server) as streams, ClientSession(*streams) as client:
        await client.initialize()
        print([tool.name for tool in (await client.list_tools()).tools],flush=True)
        async def call(name,**args):
            response = await client.call_tool(name,args)
            assert not response.isError,response.content
            return response.content[0].text
        uid = await call('submit',project='demo',model=sys.argv[1] if len(sys.argv)>1 else '',
                         goal='Read calc.py. Fix add to return a+b. Write calc.py then finish.')
        print(uid,flush=True)
        for _ in range(20):
            outcome = await call('result',task_id=uid,wait_seconds=30)
            print(outcome,flush=True)
            if lai.result(uid)['status'] not in ('running','queued'):
                break
        assert lai.result(uid)['status']=='passed'
        assert 'return' in await call('detail',task_id=uid,kind='patch')
        assert 'a - b' in (store.S/'demo/calc.py').read_text()


if __name__=='__main__':
    asyncio.run(main())
