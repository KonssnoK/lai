import unittest
from io import BytesIO

import qwen4_lora


class AdapterTests(unittest.TestCase):
    def test_expert_rank_layout(self):
        source=bytearray(2048*2*256*4)
        words=memoryview(source).cast('I')
        samples=[(0,0,0),(20,1,39),(20,0,39),(2047,1,255)]
        for i,(row,rank,expert) in enumerate(samples,1):
            words[(row*2+rank)*256+expert]=i
        out=memoryview(qwen4_lora.expert_b(source)).cast('I')
        for i,(row,rank,expert) in enumerate(samples,1):
            self.assertEqual(out[(expert*2048+row)*2+rank],i)

    def test_reject_other_adapters(self):
        with self.assertRaisesRegex(ValueError,'tensor count'):
            qwen4_lora.convert(BytesIO((2).to_bytes(8,'little')+b'{}'),BytesIO())
