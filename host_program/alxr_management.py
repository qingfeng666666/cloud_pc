"""ALXR screenshot views over the existing authenticated, host-owned CLDC peer.

The headset pushes page changes. No extra listener, device connection, activation
change or polling of the headset's event queue is needed.
"""
import asyncio
import base64
import io
import logging
import re
import uuid

LOG = logging.getLogger('cloud.host.alxr_management')


def compact_jpeg(encoded):
    from PIL import Image, ImageOps
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) > 8_000_000:
        raise ValueError('Screenshot exceeds limit')
    with Image.open(io.BytesIO(raw)) as source:
        image = ImageOps.pad(source.convert('RGB'), (640, 360), color=(20, 28, 45))
    for quality in (65, 50, 35):
        out = io.BytesIO()
        image.save(out, 'JPEG', quality=quality)
        result = base64.b64encode(out.getvalue()).decode('ascii')
        if len(result) <= 48000:
            return result
    raise ValueError('Screenshot cannot fit receiver limit')


class AlxrManagement:
    def __init__(self, api):
        self.api = api
        self.streams = {}
        self.catalogs = {}

    def catalog(self):
        return [{'id': c.slave_id, 'label': (c.slave_name or c.address)[:60] +
                 (' · 在线' if c.is_connected else ' · 离线')}
                for c in self.api._clients.values()][:64]

    async def command(self, device, body):
        peer = device.get('peer')
        if not peer or peer.closed:
            raise ConnectionError('ALXR disconnected')
        result = await peer.request(0x0501, 0x0581, body)
        if not result.get('ok'):
            raise RuntimeError(str(result.get('error', 'ALXR rejected UI command'))[:160])
        return result

    def opened(self, device):
        if 'management_ui_v1' not in device.get('capabilities', []):
            return
        key = id(device)
        self.stop(device)
        async def publish_catalog():
            previous = None
            try:
                while device.get('peer') and not device['peer'].closed:
                    current = self.catalog()
                    if current != previous:
                        await self.command(device, {'action': 'set_management_devices', 'devices': current})
                        previous = current
                    await asyncio.sleep(5)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOG.warning('catalog ended: %s', type(exc).__name__)
        self.catalogs[key] = asyncio.create_task(publish_catalog())

    def observe(self, device, body):
        screens = body.get('screens')
        if not isinstance(screens, list) or len(screens) > 4:
            return
        wanted = {}
        for row in screens:
            if not isinstance(row, dict):
                return
            screen, source = row.get('screen_id'), row.get('source')
            if not isinstance(screen, str) or not re.fullmatch(r'[A-Za-z0-9_:-]{1,128}', screen):
                return
            if not isinstance(source, str):
                return
            if source == 'host_desktop' or (source.startswith('slave:') and source[6:] in self.api._clients):
                wanted[screen] = source
        key = id(device)
        streams = self.streams.setdefault(key, {})
        for screen, (source, task) in list(streams.items()):
            if wanted.get(screen) != source or task.done():
                task.cancel()
                del streams[screen]
        for screen, source in wanted.items():
            if screen not in streams:
                streams[screen] = (source, asyncio.create_task(self.stream(device, screen, source)))

    async def capture(self, source):
        if source == 'host_desktop':
            from cloud_pc.host_program.screen_capture import capture_host_screen
            result = await asyncio.to_thread(capture_host_screen)
        else:
            client = self.api._clients[source[6:]]
            if not client.is_connected:
                raise ConnectionError('从机未连接，请在管理界面连接后重试')
            result = await self.api.management_screenshot({'slave_host': client.host_ip, 'slave_port': client.port})
        if not result.get('ok'):
            raise RuntimeError(str(result.get('error', '截图失败'))[:120])
        return await asyncio.to_thread(compact_jpeg, result['image_base64'])

    async def stream(self, device, screen, source):
        LOG.info('screenshot view opened source=%s screen=%s', source, screen)
        previous_error = None
        try:
            while True:
                started = asyncio.get_running_loop().time()
                try:
                    encoded = await self.capture(source)
                    chunks = [encoded[i:i+6000] for i in range(0, len(encoded), 6000)]
                    transfer = uuid.uuid4().hex[:12]
                    for index, chunk in enumerate(chunks):
                        await self.command(device, {'action': 'update_screen_snapshot_chunk',
                            'screen_id': screen, 'transfer_id': transfer, 'chunk_index': index,
                            'chunk_count': len(chunks), 'jpeg_base64_chunk': chunk})
                    previous_error = None
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    error = str(exc)[:120]
                    if error != previous_error:
                        LOG.warning('screenshot source=%s failed: %s', source, error)
                        previous_error = error
                        try:
                            await self.command(device, {'action': 'set_screen_status',
                                'screen_id': screen, 'text': error})
                        except Exception:
                            pass
                await asyncio.sleep(max(0.05, 1.0 - (asyncio.get_running_loop().time()-started)))
        except asyncio.CancelledError:
            LOG.info('screenshot view closed source=%s screen=%s', source, screen)
            raise

    def stop(self, device):
        key = id(device)
        tasks = [t for _, t in self.streams.pop(key, {}).values()]
        catalog = self.catalogs.pop(key, None)
        if catalog:
            tasks.append(catalog)
        for task in tasks:
            task.cancel()
        return tasks

    async def close(self):
        tasks = list(self.catalogs.values()) + [t for streams in self.streams.values() for _, t in streams.values()]
        self.catalogs.clear()
        self.streams.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
