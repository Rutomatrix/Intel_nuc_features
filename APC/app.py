#!/usr/bin/env python3
"""
APC Power Control API Server
Runs on port 1122 with aiohttp
Provides endpoints: /apc-power-on and /apc-power-off
"""

import re
import os
import stat
import functools
import struct
import asyncio
import subprocess
from typing import Callable
from aiohttp import web
from aiohttp.web import Request, Response, Application
import paramiko
from functools import wraps
import argparse
import signal

# Logger setup (simple since we're running standalone)
import logging

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
get_logger = logging.getLogger

# Default configuration (will be overridden by command-line args)
DEFAULT_PDU_OUTLET_SUT = "1"
DEFAULT_PDU_TYPE = "apc"
SERVER_HOST = "0.0.0.0"
SERVER_PORT = 1122

# Global variables that will be set after argument parsing
PDU_OUTLET_SUT = DEFAULT_PDU_OUTLET_SUT
PDU_TYPE = DEFAULT_PDU_TYPE


class ApcApi:
    def __init__(self) -> None:
        pass

    async def execute_gpio_command(self):
        try:
            get_logger(__name__).info("Executing GPIO command...")
            process = await asyncio.create_subprocess_exec(
                'raspi-gpio', 'set', '8', 'ip',
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE
            )
            stdout, stderr = await process.communicate()

            if process.returncode != 0:
                get_logger(__name__).error(f"Error executing GPIO command: {stderr.decode()}")
                return f"Error executing GPIO command: {stderr.decode()}"
            get_logger(__name__).info(f"GPIO command executed successfully: {stdout.decode()}")
            return "GPIO command executed successfully"
        except FileNotFoundError:
            get_logger(__name__).warning("raspi-gpio command not found (not running on Raspberry Pi?)")
            return "GPIO command skipped (not on Raspberry Pi)"
        except Exception as e:
            get_logger(__name__).error(f"Exception during GPIO command execution: {str(e)}")
            return f"Exception during GPIO command execution: {str(e)}"

    async def power_off(self, ip_address, username, password, pdu_outlet_sut=None, pdu_type=None):
        # Use global defaults if parameters not provided
        if pdu_outlet_sut is None:
            pdu_outlet_sut = PDU_OUTLET_SUT
        if pdu_type is None:
            pdu_type = PDU_TYPE
            
        try:
            ssh_client = paramiko.SSHClient()
            ssh_client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            ssh_client.connect(ip_address, username=username, password=password, timeout=30)
            get_logger(__name__).info(f"Connected successfully to {ip_address}")

            if pdu_type.lower() == "raritan":
                ssh_shell = ssh_client.invoke_shell()
                await asyncio.sleep(2)

                get_logger(__name__).info("Powering off...")
                ssh_shell.send(f"power outlets {pdu_outlet_sut} OFF\n")
                await asyncio.sleep(2)
                ssh_shell.send("y\n")
                await asyncio.sleep(180)

            elif pdu_type.lower() == "apc":
                await asyncio.sleep(2)
                get_logger(__name__).info(f"Powering off outlet {pdu_outlet_sut}...")
                stdin, stdout, stderr = ssh_client.exec_command(f'olOff {pdu_outlet_sut}')
                output = stdout.read().decode()
                error = stderr.read().decode()
                get_logger(__name__).info(f"Command 'olOff {pdu_outlet_sut}' output:\n{output}")
                if error:
                    get_logger(__name__).warning(f"Command stderr: {error}")
                await asyncio.sleep(2)

            ssh_client.close()
            get_logger(__name__).info("SSH connection closed.")
            return f"Power off successful for outlet {pdu_outlet_sut}", 200

        except paramiko.AuthenticationException:
            get_logger(__name__).error("Authentication failed. Please check your credentials.")
            return "Authentication failed. Please check your credentials.", 400
        except paramiko.SSHException as e:
            get_logger(__name__).error(f"SSH error: {str(e)}")
            return f"SSH error: {str(e)}", 500
        except Exception as e:
            get_logger(__name__).error(f"An error occurred: {str(e)}")
            return f"An error occurred: {str(e)}", 500

    async def power_on(self, ip_address, username, password, pdu_outlet_sut=None, pdu_type=None):
        # Use global defaults if parameters not provided
        if pdu_outlet_sut is None:
            pdu_outlet_sut = PDU_OUTLET_SUT
        if pdu_type is None:
            pdu_type = PDU_TYPE
            
        try:
            ssh_client = paramiko.SSHClient()
            ssh_client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            ssh_client.connect(ip_address, username=username, password=password, timeout=30)
            get_logger(__name__).info(f"Connected successfully to {ip_address}")

            if pdu_type.lower() == "raritan":
                ssh_shell = ssh_client.invoke_shell()
                await asyncio.sleep(2)

                get_logger(__name__).info("Powering on...")
                ssh_shell.send(f"power outlets {pdu_outlet_sut} ON\n")
                await asyncio.sleep(2)
                ssh_shell.send("y\n")
                await asyncio.sleep(180)

            elif pdu_type.lower() == "apc":
                await asyncio.sleep(2)
                get_logger(__name__).info(f"Powering on outlet {pdu_outlet_sut}...")
                stdin, stdout, stderr = ssh_client.exec_command(f'olOn {pdu_outlet_sut}')
                output = stdout.read().decode()
                error = stderr.read().decode()
                get_logger(__name__).info(f"Command 'olOn {pdu_outlet_sut}' output:\n{output}")
                if error:
                    get_logger(__name__).warning(f"Command stderr: {error}")
                await asyncio.sleep(2)

            await asyncio.sleep(120)
            ssh_client.close()
            get_logger(__name__).info("SSH connection closed.")
            return f"Power on successful for outlet {pdu_outlet_sut}", 200

        except paramiko.AuthenticationException:
            get_logger(__name__).error("Authentication failed. Please check your credentials.")
            return "Authentication failed. Please check your credentials.", 400
        except paramiko.SSHException as e:
            get_logger(__name__).error(f"SSH error: {str(e)}")
            return f"SSH error: {str(e)}", 500
        except Exception as e:
            get_logger(__name__).error(f"An error occurred: {str(e)}")
            return f"An error occurred: {str(e)}", 500


def make_json_response(data, status=200):
    """Create JSON response similar to the original module"""
    return web.json_response(data, status=status)


class ApcApiHandler:
    """HTTP handler for APC API endpoints"""
    
    def __init__(self):
        self.api = ApcApi()
    
    async def apc_power_off(self, request: Request) -> Response:
        """POST /apc-power-off - Power off a PDU outlet"""
        try:
            data = await request.json()
            ip_address = data.get('ip_address')
            username = data.get('username')
            password = data.get('password')
            pdu_outlet = data.get('pdu_outlet_sut')
            pdu_type = data.get('pdu_type')

            if not all([ip_address, username, password]):
                return make_json_response(
                    {"error": "IP address, username, and password are required fields."},
                    status=400
                )

            message, status_code = await self.api.power_off(
                ip_address, username, password, pdu_outlet, pdu_type
            )
            return make_json_response({"message": message}, status=status_code)

        except Exception as e:
            get_logger(__name__).error(f"Request processing error: {str(e)}", exc_info=True)
            return make_json_response(
                {"error": f"An error occurred processing the request: {str(e)}"},
                status=500
            )
    
    async def apc_power_on(self, request: Request) -> Response:
        """POST /apc-power-on - Power on a PDU outlet"""
        try:
            data = await request.json()
            ip_address = data.get('ip_address')
            username = data.get('username')
            password = data.get('password')
            pdu_outlet = data.get('pdu_outlet_sut')
            pdu_type = data.get('pdu_type')

            if not all([ip_address, username, password]):
                return make_json_response(
                    {"error": "IP address, username, and password are required fields."},
                    status=400
                )

            # Execute GPIO command before power on
            gpio_result = await self.api.execute_gpio_command()
            if "Error" in gpio_result and "skipped" not in gpio_result:
                return make_json_response({"error": gpio_result}, status=500)

            message, status_code = await self.api.power_on(
                ip_address, username, password, pdu_outlet, pdu_type
            )
            return make_json_response({"message": message}, status=status_code)

        except Exception as e:
            get_logger(__name__).error(f"Request processing error: {str(e)}", exc_info=True)
            return make_json_response(
                {"error": f"An error occurred processing the request: {str(e)}"},
                status=500
            )
    
    async def health_check(self, request: Request) -> Response:
        """GET /health - Health check endpoint"""
        return make_json_response({
            "status": "ok",
            "service": "APC Power Control API",
            "version": "1.0.0"
        }, status=200)
    
    async def index(self, request: Request) -> Response:
        """GET / - Basic info page"""
        return web.Response(
            text=f"""
            <html>
            <head><title>APC Power Control API</title></head>
            <body style="font-family: Arial; padding: 20px;">
                <h1>🔌 APC Power Control API</h1>
                <p>Available endpoints:</p>
                <ul>
                    <li><strong>POST /apc-power-on</strong> - Power on PDU outlet</li>
                    <li><strong>POST /apc-power-off</strong> - Power off PDU outlet</li>
                    <li><strong>GET /health</strong> - Health check</li>
                </ul>
                <h2>Default Configuration:</h2>
                <ul>
                    <li>Default Outlet: {PDU_OUTLET_SUT}</li>
                    <li>Default PDU Type: {PDU_TYPE}</li>
                </ul>
                <h2>Example Request:</h2>
                <pre>
{{
    "ip_address": "192.168.1.100",
    "username": "apc",
    "password": "apc_password",
    "pdu_outlet_sut": "1",
    "pdu_type": "apc"
}}
                </pre>
                <p><em>Note: pdu_outlet_sut and pdu_type are optional. If not provided, defaults are used.</em></p>
            </body>
            </html>
            """,
            content_type="text/html"
        )


async def create_app() -> Application:
    """Create and configure the aiohttp application"""
    handler = ApcApiHandler()
    
    app = web.Application()
    
    # Register routes
    app.router.add_post('/apc-power-off', handler.apc_power_off)
    app.router.add_post('/apc-power-on', handler.apc_power_on)
    app.router.add_get('/health', handler.health_check)
    app.router.add_get('/', handler.index)
    
    return app


async def cleanup(app: Application):
    """Cleanup on shutdown"""
    get_logger(__name__).info("Shutting down APC Power Control API...")


def update_global_config(args):
    """Update global configuration with command-line arguments"""
    global PDU_OUTLET_SUT, PDU_TYPE, SERVER_HOST, SERVER_PORT
    
    PDU_OUTLET_SUT = args.outlet
    PDU_TYPE = args.pdu_type
    SERVER_HOST = args.host
    SERVER_PORT = args.port


def main():
    """Main entry point"""
    parser = argparse.ArgumentParser(description='APC Power Control API Server')
    parser.add_argument('--host', type=str, default=SERVER_HOST,
                        help=f'Host to bind to (default: {SERVER_HOST})')
    parser.add_argument('--port', type=int, default=SERVER_PORT,
                        help=f'Port to bind to (default: {SERVER_PORT})')
    parser.add_argument('--outlet', type=str, default=DEFAULT_PDU_OUTLET_SUT,
                        help=f'Default PDU outlet (default: {DEFAULT_PDU_OUTLET_SUT})')
    parser.add_argument('--pdu-type', type=str, default=DEFAULT_PDU_TYPE,
                        choices=['apc', 'raritan'],
                        help=f'PDU type (default: {DEFAULT_PDU_TYPE})')
    
    args = parser.parse_args()
    
    # Update global configuration before any API methods use them
    update_global_config(args)
    
    # Print startup banner
    print("\n" + "=" * 60)
    print("🔌 APC Power Control API Server")
    print("=" * 60)
    print(f"📍 Host: {SERVER_HOST}")
    print(f"🔌 Port: {SERVER_PORT}")
    print(f"⚡ Default Outlet: {PDU_OUTLET_SUT}")
    print(f"📡 PDU Type: {PDU_TYPE}")
    print("-" * 60)
    print("📡 Endpoints:")
    print(f"   POST http://{SERVER_HOST}:{SERVER_PORT}/apc-power-on")
    print(f"   POST http://{SERVER_HOST}:{SERVER_PORT}/apc-power-off")
    print(f"   GET  http://{SERVER_HOST}:{SERVER_PORT}/health")
    print(f"   GET  http://{SERVER_HOST}:{SERVER_PORT}/")
    print("=" * 60)
    print("\n🚀 Server starting...\n")
    
    # Create and run the app
    app = asyncio.run(create_app())
    
    # Setup signal handlers for graceful shutdown
    def signal_handler():
        print("\n🛑 Shutting down gracefully...")
        asyncio.get_event_loop().stop()
    
    # Run the server
    web.run_app(app, host=SERVER_HOST, port=SERVER_PORT)


if __name__ == "__main__":
    main()