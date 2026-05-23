"""Patched VncDockerPlaywrightBrowser with HTTPS support for VNC URLs.

This file patches the vnc_address property to return https:// URLs
for proper SSL-proxied Live View in Magentic-UI.
"""
from __future__ import annotations

import asyncio
import logging
import os

from pathlib import Path
import secrets
import socket
from autogen_core import Component
import docker
from docker.models.containers import Container
from pydantic import BaseModel

from .base_playwright_browser import DockerPlaywrightBrowser
from ...._docker import BROWSER_IMAGE


# Configure logging
logger = logging.getLogger(__name__)

# Environment variables to control VNC configuration
VNC_PROTOCOL = os.environ.get("VNC_PROTOCOL", "https")
# NOVNC_PORT: The port used in external URLs (what frontend sees)
NOVNC_PORT = int(os.environ.get("NOVNC_PORT", "6080"))
# NOVNC_BIND_PORT: The actual port VNC container binds to (for Traefik to proxy)
# If not set, defaults to NOVNC_PORT (backward compatible)
NOVNC_BIND_PORT = int(os.environ.get("NOVNC_BIND_PORT", str(NOVNC_PORT)))
# VNC_HOST overrides the hostname in VNC URLs for external access
VNC_HOST = os.environ.get("VNC_HOST", "")


class VncDockerPlaywrightBrowserConfig(BaseModel):
    """
    Configuration for the VNC Docker Playwright Browser.
    PATCHED: Uses NOVNC_PORT env var for default port
    """

    bind_dir: Path
    image: str = BROWSER_IMAGE
    playwright_port: int = 37367
    novnc_port: int = NOVNC_PORT  # Uses env var default
    playwright_websocket_path: str | None = None
    inside_docker: bool = True
    network_name: str = "my-network"


class VncDockerPlaywrightBrowser(
    DockerPlaywrightBrowser, Component[VncDockerPlaywrightBrowserConfig]
):
    f"""
    A Docker-based Playwright browser implementation with VNC support for visual interaction.
    Provides both programmatic browser control via Playwright and visual access through noVNC.

    PATCHED: Returns https:// URLs for vnc_address when VNC_PROTOCOL=https

    Args:
        bind_dir (Path): Directory to bind mount into the container for file access.
        image (str, optional): Docker image name for the VNC-enabled browser. Default: "{BROWSER_IMAGE}".
        playwright_port (int, optional): Port for Playwright WebSocket connection. Default: 37367.
        playwright_websocket_path (str | None, optional): Custom WebSocket path. If None, generates random path.
        novnc_port (int, optional): Port for noVNC web interface. Default: 6080.
        inside_docker (bool, optional): Whether the client is running inside Docker. Default: True.
        network_name (str, optional): Docker network name for container communication. Default: `my-network`.

    Properties:
        browser_address (str): WebSocket URL for Playwright connection.
        vnc_address (str): HTTP/HTTPS URL for noVNC web interface (protocol controlled by VNC_PROTOCOL env).

    Example:
        ```python
        browser = VncDockerPlaywrightBrowser(
            bind_dir=Path("./workspace"),
            playwright_port=37367,
            novnc_port=6080
        )
        await browser.start()
        # Access browser programmatically via Playwright
        # Access visual interface via noVNC at browser.vnc_address
        await browser.close()
        ```

    Note:
        Requires the Docker image to be available locally.
    """

    component_config_schema = VncDockerPlaywrightBrowserConfig
    component_type = "other"

    def __init__(
        self,
        *,
        bind_dir: Path,
        image: str = BROWSER_IMAGE,
        playwright_port: int = 37367,
        playwright_websocket_path: str | None = None,
        novnc_port: int = NOVNC_PORT,  # Uses env var default
        inside_docker: bool = True,
        network_name: str = "my-network",
    ):
        super().__init__()
        self._bind_dir = bind_dir
        self._image = image
        self._playwright_port = playwright_port
        self._novnc_port = novnc_port
        self._playwright_websocket_path = (
            playwright_websocket_path or secrets.token_hex(16)
        )
        self._inside_docker = inside_docker
        self._network_name = network_name
        self._hostname = (
            f"magentic-ui-vnc-browser_{self._playwright_websocket_path}_{self._novnc_port}"
            if inside_docker
            else "127.0.0.1"
        )
        self._docker_name = f"magentic-ui-vnc-browser_{self._playwright_websocket_path}_{self._novnc_port}"

    def _get_available_port(self) -> tuple[int, socket.socket]:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        return port, s

    # TODO: This is a temporary solution to avoid port conflicts. Ideally we should allow docker to tell us which sockets to use
    def _generate_new_browser_address(self) -> None:
        """
        Generate new ports for Playwright and noVNC.
        """
        self._playwright_port, playwright_sock = self._get_available_port()
        self._novnc_port, novnc_sock = self._get_available_port()
        self._hostname = (
            f"magentic-ui-vnc-browser_{self._playwright_websocket_path}_{self._novnc_port}"
            if self._inside_docker
            else "127.0.0.1"
        )
        self._docker_name = f"magentic-ui-vnc-browser_{self._playwright_websocket_path}_{self._novnc_port}"
        playwright_sock.close()
        novnc_sock.close()

    @property
    def browser_address(self) -> str:
        """
        Get the address of the Playwright browser.
        """
        return f"ws://{self._hostname}:{self._playwright_port}/{self._playwright_websocket_path}"

    @property
    def vnc_address(self) -> str:
        """
        Get the address of the noVNC server.
        PATCHED: Returns https:// when VNC_PROTOCOL env is set to https
        Uses VNC_HOST env var for external hostname:port if set
        """
        if VNC_HOST:
            # VNC_HOST includes the external port (e.g., fara.h.lanxcape.com:6080)
            return f"{VNC_PROTOCOL}://{VNC_HOST}/vnc.html"
        else:
            # Fallback to internal hostname with internal port
            return f"{VNC_PROTOCOL}://{self._hostname}:{self._novnc_port}/vnc.html"

    @property
    def novnc_port(self) -> int:
        """
        Get the address of the noVNC server.
        """
        return self._novnc_port

    @property
    def playwright_port(self) -> int:
        """
        Get the address of the noVNC server.
        """
        return self._playwright_port

    async def create_container(self) -> Container:
        """
        Start a headless Playwright browser using the official Playwright Docker image.
        PATCHED: Uses NOVNC_BIND_PORT for actual port binding to avoid Traefik conflict
        """
        # Use NOVNC_BIND_PORT for container port binding, NOVNC_PORT for container internal port
        bind_port = NOVNC_BIND_PORT
        logger.info(
            f"Starting headless Playwright browser on port {self._playwright_port}, VNC bind port {bind_port}..."
        )

        client = docker.from_env()

        return await asyncio.to_thread(
            client.containers.create,
            name=self._docker_name,
            image=self._image,
            detach=True,
            auto_remove=True,
            network=self._network_name if self._inside_docker else None,
            ports={
                f"{self._playwright_port}/tcp": self._playwright_port,
                # PATCHED: Bind container port to NOVNC_BIND_PORT on host
                # Container internally uses self._novnc_port, exposed on host as bind_port
                f"{self._novnc_port}/tcp": bind_port,
            },
            volumes={
                str(self._bind_dir.resolve()): {"bind": "/workspace", "mode": "rw"}
            },
            environment={
                "PLAYWRIGHT_WS_PATH": self._playwright_websocket_path,
                "PLAYWRIGHT_PORT": str(self._playwright_port),
                "NO_VNC_PORT": str(self._novnc_port),
            },
        )

    def _to_config(self) -> VncDockerPlaywrightBrowserConfig:
        return VncDockerPlaywrightBrowserConfig(
            bind_dir=self._bind_dir,
            image=self._image,
            playwright_port=self._playwright_port,
            novnc_port=self._novnc_port,
            playwright_websocket_path=self._playwright_websocket_path,
            inside_docker=self._inside_docker,
            network_name=self._network_name,
        )

    @classmethod
    def _from_config(
        cls, config: VncDockerPlaywrightBrowserConfig
    ) -> VncDockerPlaywrightBrowser:
        return cls(
            bind_dir=config.bind_dir,
            image=config.image,
            playwright_port=config.playwright_port,
            novnc_port=config.novnc_port,
            playwright_websocket_path=config.playwright_websocket_path,
            inside_docker=config.inside_docker,
            network_name=config.network_name,
        )
