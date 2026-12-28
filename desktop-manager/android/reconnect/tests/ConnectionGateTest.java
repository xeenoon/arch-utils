package io.github.archutils.reconnect;

public final class ConnectionGateTest {
    public static void main(String[] args) {
        ConnectionGate<Integer> gate = new ConnectionGate<>();
        assert !gate.shouldRequest(false, true, false);
        assert gate.arrived(1);
        assert !gate.arrived(1);
        assert !gate.shouldRequest(true, true, false);
        assert gate.shouldRequest(false, true, false);
        assert !gate.shouldRequest(false, true, false);
        assert !gate.arrived(1);
        assert !gate.shouldRequest(false, true, false);

        assert gate.arrived(2);
        gate.lost(1);
        assert gate.shouldRequest(false, true, false);
        assert gate.arrived(3);
        gate.lost(3);
        assert !gate.shouldRequest(false, true, false);

        assert gate.arrived(4);
        assert !gate.shouldRequest(false, true, true);
        assert !gate.shouldRequest(false, true, false);
        assert gate.arrived(5);
        assert !gate.shouldRequest(false, false, false);
        assert !gate.shouldRequest(false, true, false);
        gate.lost(5);
        assert gate.arrived(6);
        assert gate.shouldRequest(false, true, false);
        System.out.println("Connection lifecycle checks passed");
    }
}
