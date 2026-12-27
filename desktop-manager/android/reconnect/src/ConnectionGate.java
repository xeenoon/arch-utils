package io.github.archutils.reconnect;

/** Consume each Wi-Fi connection once, even if Android declines the request. */
final class ConnectionGate<T> {
    private T current;
    private boolean pending;

    boolean arrived(T network) {
        if (network.equals(current)) return false;
        current = network;
        pending = true;
        return true;
    }

    void lost(T network) {
        if (network.equals(current)) {
            current = null;
            pending = false;
        }
    }

    boolean shouldRequest(boolean locked, boolean permitted, boolean alreadyOn) {
        if (!pending || locked) return false;
        pending = false;
        return permitted && !alreadyOn;
    }
}
