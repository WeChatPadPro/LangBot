"""Short-lived GWPad QR flows scoped to one operator, workspace and bot."""

import asyncio
import base64
import hashlib
import os
import re
import secrets
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import aiohttp

from langbot.pkg.platform.adapters.gwpad.client import CLOUD_API, endpoint, login_state
from langbot.pkg.utils import httpclient


def image(value):
    if isinstance(value, str) and len(value) < 1_000_000:
        if re.fullmatch(r'data:image/(?:png|jpeg|jpg);base64,[A-Za-z0-9+/=]+', value):
            try:
                base64.b64decode(value.split(',', 1)[1], validate=True)
                return value
            except ValueError:
                pass
    return ''


CONFIRMATION_TIMEOUT = 45

# Only an operator can configure a different local gateway, e.g. in Docker.
LOCAL_API = os.getenv('LANGBOT_GWPAD_LOCAL_API_URL', 'http://127.0.0.1:18062/api').strip().rstrip('/')


def trusted_api(mode, value):
    if not isinstance(value, str):
        return False
    try:
        if mode == 'local':
            return endpoint(value, '/api', ('http', 'https')) == LOCAL_API
        if mode == 'cloud':
            return endpoint(value.strip() or CLOUD_API, '/v1', ('https',)) == CLOUD_API
    except ValueError:
        pass
    return False


async def issue_token(mode, admin):
    if not trusted_api(mode, LOCAL_API if mode == 'local' else CLOUD_API):
        return None
    if not isinstance(admin, str) or not re.fullmatch(r'[!-~]{8,1024}', admin):
        return None
    if mode == 'local':
        url, header, body = LOCAL_API + '/Admin/GenAuthKey', 'X-Admin-Token', {'count': 1, 'remark': 'LangBot'}
    else:
        url, header, body = CLOUD_API + '/Cloud/AccessTokens', 'X-Admin-cloudToken', {'name': 'LangBot'}
    try:
        async with httpclient.get_session().post(
            url, json=body, headers={header: admin}, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=30)
        ) as response:
            if response.status not in (200, 201):
                return None
            result = await httpclient.read_json_limited(response)
            if not isinstance(result, dict) or result.get('ok') is False or result.get('Success') is False:
                return None
            if mode == 'local':
                if not result.get('Success') or not isinstance(result.get('Data'), dict):
                    return None
                value = result['Data'].get('token')
            else:
                value = result.get('cloud_access_token') or result.get('access_token') or result.get('token')
            if isinstance(value, str) and re.fullmatch(r'[!-~]{1,1024}', value) and value != admin:
                return value
            return None
    except (aiohttp.ClientError, TimeoutError, OSError, ValueError):
        return None


def challenge_url(mode, value):
    """Only display trusted verification pages, never arbitrary URLs or bearer data."""
    if not isinstance(value, str) or not value or '\\' in value or any(c.isspace() for c in value):
        return ''
    try:
        u = urlsplit(value)
        query = parse_qs(u.query, max_num_fields=64)
    except ValueError:
        return ''
    if any(k.lower() in ('access_token', 'admin_token', 'authcode', 'cloud_access_token') for k in query):
        return ''
    if u.scheme == 'https' and u.netloc == 'shminorshort.weixin.qq.com' and u.path == '/security/readtemplate':
        if query.get('t') in (['login_verify_entrances/w_tcaptcha'], ['w_security_center_website/w_tcaptcha']):
            return value
    if u.scheme == 'https' and u.netloc in ('weixin110.qq.com', 'security.wechat.com', 'weixin.qq.com'):
        return value
    base = (LOCAL_API if mode == 'local' else CLOUD_API).rsplit('/', 1)[0]
    if value.startswith(base + '/'):
        value = value[len(base) :]
    if re.fullmatch(r'/(?:api|v1)/Login/PadFacePage[?]challenge_id=[a-zA-Z0-9._%-]{1,256}', value):
        return base + value
    return ''


def verification_fields(result):
    # Local and Cloud can wrap the public login state in Data.data.verification.
    fields = {}
    queue = [result]
    for node in queue:
        for name, value in node.items():
            key = name.lower().replace('_', '')
            if key in ('data', 'verification') and isinstance(value, dict):
                queue.append(value)
            elif value is not None and value != '':
                fields[key] = value
    return fields


def login_device(info):
    """Report the platform only, never the display name or device identifier."""
    kind = str(info.get('loginDevice') or info.get('device_type') or '').strip().lower().split()
    if kind and kind[0] in ('mac', 'unifiedpcmac', 'macos'):
        return 'mac'
    if kind and kind[0] == 'ipad':
        return 'ipad'
    return None


class GWPadLogin:
    def __init__(self):
        self.sessions = {}
        self.busy = set()
        self.recovered = {}
        self.devices = {}

    async def request(self, credential, path, body=None):
        mode, token = credential
        base, header = (LOCAL_API, 'X-Access-Token') if mode == 'local' else (CLOUD_API, 'X-Cloud-Access-Token')
        async with httpclient.get_session().request(
            'GET' if body is None else 'POST',
            base + '/Login/' + path,
            headers={header: token},
            json=body,
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=30, connect=5),
        ) as response:
            if response.status not in (200, 400, 401, 403, 409, 410, 422, 428, 500, 502):
                raise ValueError('GWPad unavailable')
            result = await httpclient.read_json_limited(response)
            if not isinstance(result, dict):
                raise ValueError('Invalid response')
            if response.status != 200 and result.get('Success'):
                raise ValueError('Unexpected GWPad response')
            # Legacy gateway builds may encode a binding conflict as a
            # generic persistence error. Never relay the upstream message.
            if 'authcode already bound to another wxid' in str(result.get('Message', '')).lower():
                return {'Success': False, 'CodeValue': 'ACCESS_TOKEN_ACCOUNT_CONFLICT'}
            if response.status == 500 and result.get('CodeValue') != 'ACCESS_TOKEN_ACCOUNT_CONFLICT':
                raise ValueError('GWPad unavailable')
            if response.status in (401, 403) and not result.get('CodeValue'):
                result['CodeValue'] = 'INVALID_CREDENTIAL'
            return result

    async def run(self, context, bot, payload):
        config = bot.get('adapter_config')
        if not isinstance(config, dict) or not context.workspace_uuid:
            return {'state': 'configuration'}
        token = config.get('access_token')
        if not isinstance(token, str) or not re.fullmatch(r'[!-~]{1,1024}', token.strip()):
            return {'state': 'configuration'}
        token = token.strip()
        mode = config.get('mode', 'local')
        supported = trusted_api(mode, config.get('api_url') or '')
        if not (
            context.account_uuid and bot.get('adapter') == 'gwpad' and supported and token and isinstance(payload, dict)
        ):
            return {'state': 'configuration'}
        key = (context.workspace_uuid, bot['uuid'])
        owner = (context.account_uuid, mode, hashlib.sha256(token.encode()).digest())
        if key in self.busy:
            return {'state': 'busy'}
        self.busy.add(key)
        try:
            self.sessions = {k: v for k, v in self.sessions.items() if v['end'] > time.monotonic()}
            view = await self.step(key, owner, (mode, token), payload)
            if view.get('session') and key in self.sessions:
                return {**view, 'qr_device': self.sessions[key]['mode']}
            return view
        except (aiohttp.ClientError, TimeoutError, ValueError, TypeError, OSError):
            return {'state': 'unavailable'}
        finally:
            self.busy.discard(key)

    async def device_view(self, key, owner, token, current, state, status):
        info = status.get('Data')
        info = info if isinstance(info, dict) else {}
        device = login_device(info)
        # Older status responses omit the platform. Never
        # carry the receipt over to a different account or login generation.
        stamp = info.get('loginAt')
        generation = (owner[1:], stamp, info.get('wxid'))
        cached = self.devices.get(key)
        if cached and cached[0] != generation:
            self.devices.pop(key, None)
            cached = None
        if device:
            self.devices.pop(key, None)
            return {'state': state, 'login_device': device}
        if not stamp:
            return {'state': state}
        if cached and time.monotonic() < cached[2]:
            return {'state': state, **cached[1]}
        fields = cached[1] if cached else {}
        if current and stamp != current['previous_login']:
            receipt = current.get('receipt')
            if receipt and str(receipt[0]) == str(stamp):
                fields = {'login_device': receipt[1]}
            elif current.get('confirmed') or current['view']['state'] in ('scanned', 'confirming'):
                fields = {'scan_device': current['mode']}
        # Existing logins may predate this process. Query only an established
        # session, and verify both the account and its generation before use.
        if (
            state == 'online'
            and not fields.get('login_device')
            and info.get('sessionReady') is True
            and info.get('wxid')
        ):
            try:
                async with asyncio.timeout(3):
                    result = await self.request(token, 'GetCacheInfo', {})
                data = result.get('Data')
                if (
                    result.get('Success') is True
                    and isinstance(data, dict)
                    and data.get('session_ready') is True
                    and data.get('wxid') == info['wxid']
                    and str(data.get('login_at')) == str(stamp)
                    and (verified := login_device(data))
                ):
                    fields = {'login_device': verified}
            except (aiohttp.ClientError, TimeoutError, ValueError, TypeError, OSError):
                pass  # An optional platform lookup must never invalidate a login.
        ttl = 1800 if 'login_device' in fields else (60 if state == 'online' else 0)
        self.devices[key] = (generation, fields, time.monotonic() + ttl)
        return {'state': state, **fields}

    async def step(self, key, owner, token, payload):
        current = self.sessions.get(key)
        mode = payload.get('mode')
        if mode not in ('ipad', 'mac'):
            return {'state': 'invalid'}
        if current and current['owner'][1:] != owner[1:]:
            # The saved gateway or account changed. Never let its predecessor
            # occupy the bot slot, even if the previous QR is still valid.
            self.sessions.pop(key, None)
            self.recovered.pop(key, None)
            current = None
        polling = 'session' in payload
        passive = payload.get('status_only') is True
        if (
            polling
            and current
            and (current['owner'] != owner or current['mode'] != mode or current['session'] != payload['session'])
        ):
            return {'state': 'expired'}
        status = await self.request(token, 'GetLoginStatus?autoLogin=false')
        state = login_state(status)
        info = status.get('Data') if isinstance(status.get('Data'), dict) else {}
        # A confirmed session can outlive the QR or a LangBot restart. Never
        # re-submit the consumed QR. Permit one recovery per login generation.
        if state == 'initializing' and info.get('sessionReady') is True and info.get('loginAt'):
            generation = (owner[2], info['loginAt'])
            owns_flow = not current or current['owner'] == owner
            if not passive and owns_flow and (current or not polling) and self.recovered.get(key) != generation:
                self.recovered[key] = generation
                status = await self.request(token, 'GetLoginStatus?autoLogin=true')
                state = login_state(status)
                if state == 'offline':
                    state = 'sync_failed'
        if state in ('offline', 'unbound', 'credential', 'conflict', 'protected'):
            self.devices.pop(key, None)
        if state == 'online':
            self.sessions.pop(key, None)
            return await self.device_view(key, owner, token, current, state, status)
        if state in ('sync_pending', 'uncertain'):
            # Do not replace an in-progress QR with the old session's status.
            # A new QR here requires an explicit refresh from the operator.
            if current and (current.get('confirmed') or status['Data'].get('loginAt') != current['previous_login']):
                self.sessions.pop(key, None)
                return await self.device_view(key, owner, token, current, state, status)
            if passive or (not current and payload.get('refresh') is not True):
                return await self.device_view(key, owner, token, None, state, status)
            state = 'offline'
        if state in ('protected', 'conflict', 'credential', 'initializing', 'sync_failed'):
            # A passive status tab must not consume the login tab's chance
            # to initialize the newly authenticated session.
            if not passive or state != 'initializing':
                self.sessions.pop(key, None)
            if state == 'initializing':
                return await self.device_view(key, owner, token, current, state, status)
            return {'state': state}
        if passive:
            return {'state': state}
        if (
            current
            and 'confirming_since' in current
            and time.monotonic() - current['confirming_since'] >= CONFIRMATION_TIMEOUT
        ):
            self.sessions.pop(key, None)
            return {'state': 'confirmation_timeout'}
        if state not in ('unbound', 'offline'):
            return {'state': 'unavailable'}
        if polling and not current:
            return {'state': 'expired'}
        if not polling:
            if current and current['owner'] != owner:
                return {'state': 'busy'}
            if current:
                if current.get('confirmed') and current['mode'] != mode:
                    return {**current['view'], 'qr_device': current['mode']}
                if current.get('confirmed') or (current['mode'] == mode and payload.get('refresh') is not True):
                    return current['view']
                # A refresh can invalidate the old UUID even on a timeout.
                self.sessions.pop(key, None)
            result = await self.request(
                token,
                'GetQRMac' if mode == 'mac' else 'GetQR',
                {'DeviceName': 'MacBook Pro' if mode == 'mac' else 'iPad'},
            )
            error = login_state(result)
            if error in ('credential', 'protected', 'conflict'):
                return {'state': error}
            data = result.get('Data')
            if (
                not result.get('Success')
                or not isinstance(data, dict)
                or not isinstance(data.get('Uuid'), str)
                or not data['Uuid'].strip()
                or not image(data.get('QrBase64'))
            ):
                return {'state': 'failed'}
            session = secrets.token_urlsafe(24)
            view = {'state': 'waiting', 'image': data['QrBase64'], 'session': session}
            self.sessions[key] = dict(
                previous_login=info.get('loginAt'),
                owner=owner,
                mode=mode,
                session=session,
                uuid=data['Uuid'],
                device=result.get('DeviceId', ''),
                view=view,
                end=time.monotonic() + 600,
            )
            return view
        if current.get('confirmed'):
            return current['view']
        if mode == 'mac':
            result = await self.request(token, 'CheckMacQR', {'Uuid': current['uuid'], 'deviceID': current['device']})
        else:
            result = await self.request(token, 'CheckQR?' + urlencode({'uuid': current['uuid']}), {})
        data = verification_fields(result)
        state = str(data.get('status') or data.get('loginstate') or data.get('state') or '').lower()
        msg = str(result.get('Message', ''))
        code, reason = result.get('Code'), result.get('CodeValue')
        view = dict(current['view'])
        # Legacy Mac replies may be mapped to HTTP 401/-4 or 403/-3.
        # Only the specific verification receipts override credential errors.
        slider_done = mode == 'mac' and code == -4 and '已过滑块' in msg
        device_check = (
            mode == 'mac'
            and code == -3
            and (
                '设备验证' in msg
                or state in ('awaiting_slider', 'awaiting_verification')
                or data.get('verificationmethod') == 'slider'
            )
        )
        error = login_state(result)
        if error in ('protected', 'conflict') or (error == 'credential' and not (slider_done or device_check)):
            self.sessions.pop(key, None)
            return {'state': error}
        if (
            state in ('expired', 'cancelled', 'canceled', 'denied', 'rejected')
            or '过期' in msg
            or '取消' in msg
            or reason == 'QR_SESSION_NOT_AVAILABLE'
        ):
            self.sessions.pop(key, None)
            return {'state': 'expired'}
        if state == 'failed' or reason == 'PAD_QR_AUTH_FAILED':
            self.sessions.pop(key, None)
            return {'state': 'failed'}
        url = next(
            (
                url
                for name in ('verificationpath', 'verificationurl', 'verifyurl', 'slideurl')
                if (url := challenge_url(token[0], data.get(name)))
            ),
            '',
        )
        slider = (
            data.get('requiressliderverification') in (True, 'true', 1)
            or state == 'awaiting_slider'
            or data.get('verificationmethod') == 'slider'
            or 'w_tcaptcha' in url
        )
        face = (
            data.get('requiresfaceverification') in (True, 'true', 1)
            or state == 'awaiting_face'
            or data.get('verificationmethod') == 'face'
        )
        if slider_done:
            view = {'state': 'slider_done', 'session': current['session']}
        elif state in ('verifying_slider', 'resuming_login', 'preparing_pad_session') or '登录处理中' in msg:
            view = {'state': 'confirming', 'session': current['session']}
        elif (
            slider
            or face
            or device_check
            or url
            or state in ('awaiting_verification', 'awaiting_open')
            or reason in ('DEVICE_VERIFICATION_REQUIRED', 'VERIFICATION_REQUIRED')
        ):
            challenge = 'slider' if slider else 'face' if face else 'verify'
            if view['state'] != challenge:
                view = {'state': challenge, 'session': current['session']}
            qr = image(data.get('verificationqrbase64') or data.get('faceqrbase64'))
            if qr:
                view['image'] = qr
            if url:
                view['url'] = url
        elif (
            state in ('completed', 'success', 'online', 'logged_in', 'login_success')
            or '登录成功' in msg
            or '登陆成功' in msg
        ):
            current['confirmed'] = True
            device = login_device({'device_type': data.get('devicetype')})
            if device and data.get('loginat'):
                current['receipt'] = (data['loginat'], device)
            view = {'state': 'confirming', 'session': current['session']}
        elif (
            state in ('scanned', 'waiting_confirm', 'awaiting_confirm')
            or data.get('scanned') is True
            or '已扫码' in msg
        ):
            view = {'state': 'scanned', 'session': current['session']}
        elif not result.get('Success') and not (state == 'waiting_scan' or '等待' in msg or '未扫码' in msg):
            return {'state': 'unavailable'}
        if view['state'] == 'confirming':
            current.setdefault('confirming_since', time.monotonic())
        else:
            current.pop('confirming_since', None)
        current['view'] = view
        return view
