"""Starts the WebSocket server the evaluator connects to."""

import harness
import taskbridge

if __name__ == "__main__":
    taskbridge.run(harness.solve)
