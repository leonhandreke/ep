"""The relay's endpoints (``ep.relay``): its state, and the WebSockets an EP client
opens to lend the server its internet connection for Bandcamp and YouTube."""

from fastapi import APIRouter, Query, WebSocket

from ep.api.deps import SettingsDep
from ep.api.schemas import RelayRead
from ep.relay import RELAY

router = APIRouter(prefix="/relay", tags=["relay"])


@router.get("")
def get_relay(settings: SettingsDep) -> RelayRead:
    """Whether the server sends Bandcamp and YouTube requests through a client
    (``EP_RELAY``), and the clients connected for it. A client connects
    (``/relay/control``) only when ``enabled``."""
    return RelayRead(enabled=settings.relay and RELAY.running, clients=RELAY.clients)


@router.websocket("/control")
async def relay_control(websocket: WebSocket, name: str = Query("client", max_length=100)) -> None:
    """A client's control socket: ``{"open": id, "host", "port"}`` from the server,
    ``{"failed": id, "error"}`` from the client (``ep.relay``)."""
    if not RELAY.running:
        await websocket.close(code=4403)
        return
    await RELAY.serve_client(websocket, name)


@router.websocket("/streams/{id}")
async def relay_stream(websocket: WebSocket, id: str) -> None:
    """One relayed TCP connection: binary messages both ways (``ep.relay``)."""
    await RELAY.serve_stream(websocket, id)
