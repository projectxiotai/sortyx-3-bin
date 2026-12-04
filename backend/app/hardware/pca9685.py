"""
Sortyx 2.0 — PCA9685 I2C PWM Controller Wrapper.

Manages I2C communication with the PCA9685 16-channel PWM servo driver.
On Raspberry Pi with hardware present, uses Adafruit CircuitPython libraries.
Gracefully handles absent hardware, simulation mode, and unconfigured channels.

Hardware Architecture & Safety:
1. Standard I2C Bus 1 (SDA GPIO 2, SCL GPIO 3), Default Address 0x40, 50 Hz PWM.
2. Open = 50°, Close = 0°, Hold = 3.0s, Settle = 0.5s.
3. Channels: Bin 1 (Plastic) = 0, Bin 2 (Metal) = 1, Bin 3 (Non-Recyclable) = 2.
4. Mutex lock (asyncio.Lock) prevents concurrent movements across channels.
5. Emergency stop method to immediately close and de-energize all servos.
6. Servos MUST NEVER be powered directly from Raspberry Pi 5V header.
   External 5V supply connected to PCA9685 screw terminals is mandatory.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, Optional

from app.core.logging_config import get_logger
from app.core.exceptions import HardwareError, ServoError

logger = get_logger(__name__)


class PCA9685Controller:
    """Low-level controller for PCA9685 16-channel servo driver."""

    def __init__(
        self,
        i2c_address: int = 0x40,
        i2c_bus: int = 1,
        pwm_frequency: int = 50,
        simulation_mode: bool = True,
        actuation_range: int = 180,
    ) -> None:
        self.i2c_address = i2c_address
        self.i2c_bus = i2c_bus
        self.pwm_frequency = pwm_frequency
        self.simulation_mode = simulation_mode
        # Full physical rotation range of the connected servos. Standard
        # hobby servos = 180°; extended-range servos = 190°/270°.
        self.actuation_range = max(90, min(270, int(actuation_range)))
        self._kit = None
        # Channels whose pulse-width range has already been programmed. Writing
        # the pulse registers on EVERY motion step saturates the I2C bus and
        # makes the PCA9685 NAK transactions (Errno 121 / Errno 11), which is
        # why some channels appeared dead. Configure once, then only write the
        # angle register per step.
        self._pulse_range_applied: set[int] = set()
        self._is_connected = False
        self._current_angles: Dict[int, int] = {}
        self._lock: Optional[asyncio.Lock] = None

        if not self.simulation_mode:
            self._init_hardware()
        else:
            logger.info("PCA9685 running in SIMULATION mode — physical actuation strictly disabled.")

    def _init_hardware(self) -> None:
        """Attempt to initialize Adafruit ServoKit on Raspberry Pi."""
        try:
            from adafruit_servokit import ServoKit  # type: ignore

            self._kit = ServoKit(channels=16, address=self.i2c_address)
            if self.pwm_frequency and hasattr(self._kit, "_pca"):
                try:
                    self._kit._pca.frequency = self.pwm_frequency
                except Exception:
                    pass
            # Tell the driver the servos' real rotation span so >180° targets
            # map to the correct duty cycle instead of saturating at 180°.
            for ch in range(16):
                try:
                    self._kit.servo[ch].actuation_range = self.actuation_range
                except Exception:
                    pass
            self._is_connected = True
            logger.info(
                "PCA9685 hardware connected at address 0x%02X on bus %d (PWM=%dHz)",
                self.i2c_address,
                self.i2c_bus,
                self.pwm_frequency,
            )
        except ImportError:
            logger.warning(
                "adafruit-circuitpython-servokit is not installed. Falling back to simulation."
            )
            self.simulation_mode = True
            self._is_connected = False
        except Exception as exc:
            logger.error("Failed to connect to PCA9685 at 0x%02X: %s", self.i2c_address, exc)
            self.simulation_mode = True
            self._is_connected = False

    def _rebind_i2c_controller(self) -> None:
        """Reset the Pi 5 designware I2C controller by rebinding its platform device.

        Recovers from 'SDA stuck low' / 'timeout waiting for bus ready' faults
        that a servo-current glitch can induce mid-transaction.
        """
        import subprocess

        try:
            cmd = (
                "sudo -n sh -c '"
                "echo 1f00074000.i2c > /sys/bus/platform/drivers/i2c_designware/unbind && "
                "echo 1f00074000.i2c > /sys/bus/platform/drivers/i2c_designware/bind'"
            )
            r = subprocess.run(
                cmd, shell=True, capture_output=True, text=True, timeout=10,
            )
            if r.returncode == 0:
                logger.warning(
                    "I2C controller wedged — designware driver rebound successfully."
                )
                time.sleep(0.5)
            else:
                logger.warning(
                    "I2C controller rebind failed (needs sudo privilege for %s): %s",
                    cmd[:60], r.stderr.strip()[:120],
                )
        except Exception as exc:
            logger.warning("I2C controller rebind attempt raised: %s", exc)

    @property
    def is_connected(self) -> bool:
        """Return True if physical hardware is confirmed connected."""
        return not self.simulation_mode and self._is_connected

    def set_servo_angle(
        self,
        channel: int,
        angle: int,
        pulse_min: Optional[int] = None,
        pulse_max: Optional[int] = None,
    ) -> bool:
        """Set servo on given channel to target angle (0-180 degrees).

        Returns True on success, False if unconfigured or hardware failed.
        Angle is clamped to the configured servo actuation range.
        """
        if channel < 0 or channel > 15:
            logger.warning("Channel %s is NOT_CONFIGURED or invalid. No movement.", channel)
            return False

        clamped_angle = max(0, min(self.actuation_range, int(angle)))

        if self.simulation_mode or not self._kit:
            logger.info(
                "[SIMULATION] PCA9685 Channel %d set to %d°",
                channel,
                clamped_angle,
            )
            self._current_angles[channel] = clamped_angle
            return True

        # The Pi 5's I2C controller intermittently reports "Remote I/O error"
        # / "SDA stuck low" when servo motor noise couples onto the bus. These
        # are TRANSIENT electrical faults — retrying after a short pause
        # succeeds. (Kernel: i2c_dw_handle_tx_abort: lost arbitration)
        max_attempts = 6
        last_exc: Optional[Exception] = None

        # Escalating backoff: a "SDA stuck low" bus fault typically self-clears
        # within a couple of seconds, so total retry window ~= 2.5s.
        backoffs = (0.05, 0.10, 0.20, 0.40, 0.80, 1.0)

        for attempt in range(1, max_attempts + 1):
            try:
                servo = self._kit.servo[channel]
                if (
                    pulse_min is not None
                    and pulse_max is not None
                    and channel not in self._pulse_range_applied
                ):
                    servo.set_pulse_width_range(pulse_min, pulse_max)
                    self._pulse_range_applied.add(channel)
                servo.angle = clamped_angle
                self._current_angles[channel] = clamped_angle
                if attempt > 1:
                    logger.debug(
                        "PCA9685 Channel %d set to %d° on retry #%d",
                        channel, clamped_angle, attempt,
                    )
                else:
                    logger.debug("PCA9685 Channel %d set to %d°", channel, clamped_angle)
                return True
            except Exception as exc:
                last_exc = exc
                time.sleep(backoffs[min(attempt - 1, len(backoffs) - 1)])

                # After several failed attempts, the designware I2C controller
                # itself is wedged ("timeout waiting for bus ready" — a servo
                # noise glitch mid-transaction left it thinking the bus is
                # busy). Rebinding the platform device resets the controller
                # and restores communication without a full reboot.
                if attempt == max_attempts - 1:
                    self._rebind_i2c_controller()

        logger.error(
            "Hardware error setting servo on channel %d after %d attempts: %s",
            channel, max_attempts, last_exc,
        )
        return False

    async def move_smooth(
        self,
        channel: int,
        start_angle: int,
        target_angle: int,
        step_deg: int = 2,
        step_delay_s: float = 0.02,
        pulse_min: Optional[int] = None,
        pulse_max: Optional[int] = None,
    ) -> bool:
        """Smoothly actuate servo between start and target angle to avoid mechanical slamming."""
        if channel < 0 or channel > 15:
            logger.warning("Channel %s is NOT_CONFIGURED. Smooth movement aborted.", channel)
            return False

        start = max(0, min(self.actuation_range, int(start_angle)))
        target = max(0, min(self.actuation_range, int(target_angle)))

        if self.simulation_mode or not self._kit:
            logger.info(
                "[SIMULATION] PCA9685 Channel %d smoothly transitioning from %d° to %d° (step=%d°, delay=%.3fs)",
                channel,
                start,
                target,
                step_deg,
                step_delay_s,
            )
            self._current_angles[channel] = target
            return True

        # Program the pulse-width range ONCE before stepping; re-programming it
        # per step overloads the I2C bus (Remote I/O errors mid-motion).
        if pulse_min is not None and pulse_max is not None:
            try:
                servo = self._kit.servo[channel]
                if channel not in self._pulse_range_applied:
                    servo.set_pulse_width_range(pulse_min, pulse_max)
                    self._pulse_range_applied.add(channel)
            except Exception:
                pass

        step = step_deg if target > start else -step_deg
        current = start

        while (step > 0 and current < target) or (step < 0 and current > target):
            current += step
            if (step > 0 and current > target) or (step < 0 and current < target):
                current = target
            success = self.set_servo_angle(channel, current)
            if not success:
                return False
            await asyncio.sleep(step_delay_s)

        return True

    async def actuate_cycle(
        self,
        channel: int,
        open_deg: int = 50,
        close_deg: int = 0,
        hold_s: float = 3.0,
        settle_s: float = 0.5,
        pulse_min: Optional[int] = None,
        pulse_max: Optional[int] = None,
    ) -> bool:
        """Execute a full door/chute actuation cycle: Open -> Hold -> Close -> Settle.

        Uses an internal asyncio mutex lock to ensure no concurrent servo actions.
        """
        if channel < 0 or channel > 15:
            logger.warning("Cannot cycle invalid channel: %d", channel)
            return False

        if self._lock is None:
            self._lock = asyncio.Lock()

        async with self._lock:
            logger.info(
                "Starting actuation cycle on Channel %d (open=%d°, close=%d°, hold=%.1fs, settle=%.1fs)",
                channel,
                open_deg,
                close_deg,
                hold_s,
                settle_s,
            )

            # 1. Smoothly open to open_deg
            current = self._current_angles.get(channel, close_deg)
            open_ok = await self.move_smooth(
                channel=channel,
                start_angle=current,
                target_angle=open_deg,
                pulse_min=pulse_min,
                pulse_max=pulse_max,
            )
            if not open_ok:
                logger.error("Failed to open channel %d", channel)
                return False

            # 2. Hold in open position
            await asyncio.sleep(hold_s)

            # 3. Smoothly close back to close_deg
            close_ok = await self.move_smooth(
                channel=channel,
                start_angle=open_deg,
                target_angle=close_deg,
                pulse_min=pulse_min,
                pulse_max=pulse_max,
            )

            # 4. Settle delay
            await asyncio.sleep(settle_s)

            # 5. Disable PWM signal to prevent coil heating and buzz
            self.disable_channel(channel)

            return close_ok

    def disable_channel(self, channel: int) -> None:
        """Release servo signal to stop jitter, holding torque, and coil overheating."""
        if channel < 0 or channel > 15:
            return

        if self.simulation_mode or not self._kit:
            logger.debug("[SIMULATION] PCA9685 Channel %d PWM signal released.", channel)
            return

        try:
            self._kit.servo[channel].angle = None
            logger.debug("PCA9685 Channel %d PWM signal released.", channel)
        except Exception as exc:
            logger.debug("Could not release servo channel %d: %s", channel, exc)

    def disable_all_channels(self) -> None:
        """Release PWM signals on all 16 channels without changing servo target angles."""
        for ch in range(16):
            self.disable_channel(ch)

    def emergency_stop(self) -> None:
        """Immediately command all 16 servo channels to 0° and disable PWM signals."""
        logger.warning("PCA9685 EMERGENCY STOP triggered — resetting all channels.")
        for ch in range(16):
            try:
                if self.simulation_mode or not self._kit:
                    self._current_angles[ch] = 0
                else:
                    self._kit.servo[ch].angle = 0
                    self.disable_channel(ch)
            except Exception as exc:
                logger.debug("Emergency stop error on channel %d: %s", ch, exc)

    def diagnose_i2c(self) -> Dict[str, Any]:
        """Test I2C bus connectivity and probe for PCA9685."""
        if self.simulation_mode:
            return {
                "status": "simulation",
                "bus": self.i2c_bus,
                "address": hex(self.i2c_address),
                "connected": False,
                "message": "PCA9685 controller is running in SIMULATION mode.",
            }

        try:
            import smbus2  # type: ignore

            with smbus2.SMBus(self.i2c_bus) as bus:
                # Attempt to read MODE1 register (0x00)
                mode1 = bus.read_byte_data(self.i2c_address, 0x00)
                return {
                    "status": "online",
                    "bus": self.i2c_bus,
                    "address": hex(self.i2c_address),
                    "connected": True,
                    "mode1_register": hex(mode1),
                    "message": "PCA9685 successfully acknowledged I2C communication.",
                }
        except ImportError:
            return {
                "status": "warning",
                "bus": self.i2c_bus,
                "address": hex(self.i2c_address),
                "connected": self._is_connected,
                "message": "smbus2 module not installed for direct I2C register probe.",
            }
        except Exception as exc:
            return {
                "status": "error",
                "bus": self.i2c_bus,
                "address": hex(self.i2c_address),
                "connected": False,
                "error": str(exc),
                "message": f"Failed to communicate with PCA9685 at {hex(self.i2c_address)}.",
            }
