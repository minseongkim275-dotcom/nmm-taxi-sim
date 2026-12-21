import unittest
from micro.web import district_request


class DistrictWebTest(unittest.TestCase):
    def test_same_local_cap_and_live_dispatch_only(self):
        self.assertEqual(district_request(b'{"policy":"live","people":500}'), 500)
        for body in (
            b'{"policy":"B","people":500}',
            b'{"policy":"live","people":1001}',
            b'{"policy":"live","people":false}',
            b'{"policy":"live","people":5,"run":1}',
        ):
            with self.assertRaises(ValueError):
                district_request(body)
