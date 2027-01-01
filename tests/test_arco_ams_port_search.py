"""arco_ams: the AMS is found when another USB device has the number of its port (2027-01-01)."""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from arco_ams import link                                                                       # noqa: E402
import test_arco_ams as base                                                                    # noqa: E402

HERE, THERE = '/dev/ttyACM1', '/dev/ttyACM2'


class Rig(base.Rig):
    """`at`: where the AMS is (None: nowhere); any other port that is there belongs to a silent device"""

    def __init__(self, at, others=(), values=None, busy=()):
        cfg = {'auto_connect': 'true', 'stage': 'motion'}
        cfg.update(values or {})
        self.at, self.busy, self.asked = at, busy, []
        super(Rig, self).__init__(cfg)
        self.present = {p: True for p in others}
        if at:
            self.present[at] = True
        for ln in self.ams.links:
            if ln.find is not None:
                ln.find = self.find

    def find(self, skip=None):
        self.asked.append(skip)
        return self.at if self.at and self.at != skip else None

    def open_port(self, path, baud):
        if path in self.busy:
            raise OSError(16, 'busy')
        self.frame = base.status_frame() if path == self.at else None
        return super(Rig, self).open_port(path, baud)

    def run(self, seconds):
        for _ in range(int(seconds * 2)):
            self.reactor.t += 0.5
            self.reactor.run_due()

    def status(self):
        return self.ams.get_status(self.reactor.t)

    def opened(self):
        return [p.path for p in self.ports]


class PortSearchTest(unittest.TestCase):
    def start(self, *a, **k):
        rig = Rig(*a, **k)
        rig.ready()
        return rig

    def test_on_its_usual_port_nothing_is_looked_for(self):
        rig = self.start(HERE, others=[THERE])
        rig.run(60)
        self.assertEqual(rig.opened(), [HERE])
        self.assertEqual(rig.asked, [])
        self.assertTrue(rig.status()['responsive'])

    def test_the_usual_port_is_missing(self):
        rig = self.start(THERE)
        rig.run(10)
        self.assertEqual(rig.opened(), [THERE])
        st = rig.status()
        self.assertEqual((st['port'], st['connected'], st['responsive']), (THERE, True, True))
        said = [s for s in rig.gcode.out if THERE in s and HERE in s]
        self.assertEqual(len(said), 1, rig.gcode.out)

    def test_another_device_has_the_usual_port(self):
        rig = self.start(THERE, others=[HERE])
        rig.run(5)
        self.assertEqual(rig.opened(), [HERE])
        self.assertFalse(rig.status()['responsive'])
        rig.run(20)
        self.assertEqual(rig.opened(), [HERE, THERE])
        self.assertTrue(rig.status()['responsive'])
        self.assertFalse([s for s in rig.gcode.out if 'AMSERROR' in s])

    def test_the_usual_port_is_taken(self):
        rig = self.start(THERE, others=[HERE], busy=[HERE])
        rig.run(5)
        self.assertEqual(rig.opened(), [THERE])
        self.assertTrue(rig.status()['responsive'])

    def test_replugged_it_is_not_looked_for_on_the_other_device_again(self):
        rig = self.start(THERE, others=[HERE])
        rig.run(20)
        rig.at = None
        del rig.present[THERE]
        rig.run(10)
        self.assertFalse(rig.status()['connected'])
        self.assertEqual(rig.opened(), [HERE, THERE])
        rig.at = '/dev/ttyACM3'
        rig.present[rig.at] = True
        rig.run(10)
        self.assertEqual(rig.opened(), [HERE, THERE, '/dev/ttyACM3'])
        self.assertTrue(rig.status()['responsive'])

    def test_back_on_its_usual_port_after_a_replug(self):
        rig = self.start(THERE)
        rig.run(10)
        del rig.present[THERE]
        rig.at = HERE
        rig.present[HERE] = True
        rig.run(10)
        self.assertEqual(rig.status()['port'], HERE)
        self.assertTrue(rig.status()['responsive'])

    def test_an_ams_that_has_answered_is_not_left_when_it_goes_quiet(self):
        rig = self.start(HERE)
        rig.run(10)
        rig.ports[0].frame = None
        rig.at = THERE
        rig.present[THERE] = True
        rig.run(60)
        self.assertEqual(rig.opened(), [HERE])

    def test_silent_everywhere_does_not_alternate(self):
        rig = self.start(THERE, others=[HERE])
        for ln in rig.ams.links:
            opener = ln.opener

            def quiet(path, baud, opener=opener):
                p = opener(path, baud)
                p.frame = None
                return p
            ln.opener = quiet
        rig.run(120)
        self.assertEqual(rig.opened(), [HERE, THERE])

    def test_no_ams_at_all(self):
        rig = self.start(None)
        rig.run(20)
        self.assertEqual(rig.opened(), [])
        self.assertEqual(rig.status()['port'], HERE)

    def test_two_units_or_a_named_device_are_not_looked_for(self):
        for values in ({'dev_port2': THERE}, {'dev_port': '/dev/serial/by-id/usb-X-if00'}):
            rig = Rig(HERE, values=values)
            self.assertEqual([ln.find for ln in rig.ams.links], [None] * len(rig.ams.links), values)

    def test_a_handed_over_port_stays_closed(self):
        rig = self.start(THERE)
        rig.run(10)
        rig.ams.release_ports(600)
        rig.run(60)
        self.assertEqual(rig.opened(), [THERE])
        self.assertEqual(rig.status()['port'], THERE)            # the update asks for it after the release
        rig.ams.take_back('test')
        rig.run(5)
        self.assertEqual(rig.opened(), [THERE, THERE])


@unittest.skipIf(os.name == 'nt', 'symbolic links')
class FindAmsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def dev(self, number, name):
        path = os.path.join(os.path.realpath(self.dir), 'ttyACM%d' % number)
        open(path, 'w').close()
        os.symlink(path, os.path.join(self.dir, name))
        return path

    def find(self, skip=None):
        return link.find_ams(skip, os.path.join(self.dir, link.AMS_BY_ID.rsplit('/', 1)[1]))

    def test_only_the_one_device_with_the_name(self):
        self.assertIsNone(self.find())
        self.dev(0, 'usb-Klipper_stm32f407xx_1-if00')
        self.dev(1, 'usb-Beacon_Beacon_RevH_1-if00')
        self.assertIsNone(self.find())
        ams = self.dev(2, 'usb-STMicroelectronics_STM32_Virtual_ComPort_1-if00')
        self.assertEqual(self.find(), ams)
        self.assertIsNone(self.find(skip=ams))
        other = self.dev(3, 'usb-STMicroelectronics_STM32_Virtual_ComPort_2-if00')
        self.assertIsNone(self.find())                            # two of them: no guess
        self.assertEqual(self.find(skip=other), ams)


if __name__ == '__main__':
    unittest.main()
