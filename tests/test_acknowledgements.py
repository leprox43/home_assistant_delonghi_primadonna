"""0x83 / 0x90 / 0xE2 results are checked and 0xE1 (busy) is not a reply."""

import asyncio
import logging
import os
import sys

sys.path.append(
    os.path.abspath(
        os.path.join(
            os.path.dirname(__file__),
            "..",
            "custom_components",
        )
    )
)

import delonghi_primadonna.device as device_module  # noqa: E402
from delonghi_primadonna.device import DelongiPrimadonna  # noqa: E402

CONFIG = {
    "mac": "00:11:22:33:44:55",
    "model": "TEST",
    "name": "TEST",
}

BUSY = bytes([0xD0, 0x05, 0xE1, 0x0F, 0x00, 0x00])
START = [0x0D, 0x0D, 0x83, 0xF0, 0x02, 0x01, 0x01, 0x00, 0x67,
         0x00, 0x00, 0x06, 0x00, 0x00]


def make_device():
    device = DelongiPrimadonna(CONFIG, None)

    async def no_event(_value):
        return None

    device._event_trigger = no_event
    return device


def warnings_of(caplog):
    return [r.getMessage() for r in caplog.records
            if r.levelno == logging.WARNING]


async def deliver(device, frame, trigger=None):
    device._last_beverage_trigger = trigger
    device._device_status = None
    await device._handle_data(None, frame)


async def test_refused_start_warns(caplog):
    """The reply seen when a milk prompt was up: d0 07 83 f0 01 01."""
    device = make_device()
    with caplog.at_level(logging.DEBUG, logger=device_module.__name__):
        await deliver(device, bytes.fromhex("d00783f00101"), trigger=1)

    assert any("refused the beverage" in m for m in warnings_of(caplog))


async def test_accepted_start_and_save_do_not_warn(caplog):
    device = make_device()
    with caplog.at_level(logging.DEBUG, logger=device_module.__name__):
        # start accepted: not saved (01), prepared (00)
        await deliver(device, bytes.fromhex("d00783f00100"), trigger=1)
        # save accepted: saved (00), not prepared (01)
        await deliver(device, bytes.fromhex("d00783f00001"), trigger=0)
        # a stop answers with neither and is not judged
        await deliver(device, bytes.fromhex("d00783f00101"), trigger=2)

    assert warnings_of(caplog) == []


async def test_failed_parameter_write_warns(caplog):
    device = make_device()
    with caplog.at_level(logging.DEBUG, logger=device_module.__name__):
        await deliver(device, bytes.fromhex("d00890" "0f003f00" "0000"))
        assert warnings_of(caplog) == []
        await deliver(device, bytes.fromhex("d00890" "0f003f01" "0000"))

    messages = warnings_of(caplog)
    assert len(messages) == 1
    assert "0x3f" in messages[0]


async def test_failed_clock_set_warns(caplog):
    device = make_device()
    with caplog.at_level(logging.DEBUG, logger=device_module.__name__):
        await deliver(device, bytes.fromhex("d006e2f000" "0000"))
        assert warnings_of(caplog) == []
        await deliver(device, bytes.fromhex("d006e2f001" "0000"))

    assert any("clock" in m for m in warnings_of(caplog))


async def test_short_acknowledgements_are_ignored(caplog):
    device = make_device()
    with caplog.at_level(logging.DEBUG, logger=device_module.__name__):
        for answer_id in (0x83, 0x90, 0xE2):
            await deliver(device, bytes([0xD0, 0x02, answer_id]), trigger=1)

    assert warnings_of(caplog) == []


async def test_busy_does_not_count_as_the_reply():
    device = make_device()
    device._response_event = asyncio.Event()

    await device._handle_data(None, BUSY)

    assert device._busy_reply is True
    # It wakes the sender so that it can resend
    assert device._response_event.is_set()


async def test_busy_wakes_a_statistics_waiter_too():
    device = make_device()
    device._expected_statistics_start = 100
    device._response_event = asyncio.Event()

    await device._handle_data(None, BUSY)

    assert device._busy_reply is True
    assert device._response_event.is_set()


class BusyThenAnswerClient:
    """Busy for the first `busy_times` writes, then a real answer."""

    is_connected = True

    def __init__(self, device, answer, busy_times):
        self._device = device
        self._answer = answer
        self._busy_times = busy_times
        self.writes = 0

    async def write_gatt_char(self, _characteristic, _message):
        self.writes += 1
        frame = BUSY if self.writes <= self._busy_times else self._answer
        await self._device._handle_data(None, frame)


async def fake_connect():
    return None


async def test_busy_command_is_resent(monkeypatch):
    monkeypatch.setattr(device_module, "BUSY_RETRY_DELAY", 0)
    device = make_device()
    device._connect = fake_connect
    client = BusyThenAnswerClient(
        device, bytes.fromhex("d00783f00100"), busy_times=1
    )
    device._client = client

    result = await device.send_command(list(START), retries=3)

    assert result is True
    assert client.writes == 2
    assert device._response_event is None


async def test_busy_forever_gives_up_within_the_retries(
    monkeypatch, caplog
):
    monkeypatch.setattr(device_module, "BUSY_RETRY_DELAY", 0)
    device = make_device()
    device._connect = fake_connect
    client = BusyThenAnswerClient(device, b"", busy_times=99)
    device._client = client

    with caplog.at_level(logging.DEBUG, logger=device_module.__name__):
        result = await device.send_command(list(START), retries=3)

    assert result is False
    assert client.writes == 3
    assert any("busy" in r.getMessage() for r in caplog.records
               if r.levelno == logging.ERROR)
    assert device._response_event is None


async def test_ordinary_reply_is_not_resent():
    device = make_device()
    device._connect = fake_connect
    client = BusyThenAnswerClient(
        device, bytes.fromhex("d00783f00100"), busy_times=0
    )
    device._client = client

    assert await device.send_command(list(START), retries=3) is True
    assert client.writes == 1
