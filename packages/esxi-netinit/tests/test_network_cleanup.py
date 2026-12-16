import csv
import logging
import subprocess

import pytest

from esxi_netinit.esxhost import ESXHost

INVENTORY_COMMANDS = [
    ["/bin/esxcli", "--formatter=csv", "network", *namespace, "list"]
    for namespace in (
        ("ip", "interface"),
        ("vswitch", "standard", "portgroup"),
        ("vswitch", "standard"),
        ("vswitch", "dvs", "vmware"),
        ("vm",),
    )
]
INVENTORY_OUTPUT = [
    "Name,Netstack Instance,\nvmk0,defaultTcpipStack,\nvmk2,vmotion,\n",
    "Name,Virtual Switch,\nManagement Network,vSwitch0,\n"
    '"Storage, VLAN 20",Storage Switch,\n',
    "Name,\nvSwitch0,\nStorage Switch,\n",
    "",
    "",
]
DELETE_COMMANDS = [
    [
        "/bin/esxcli",
        "network",
        "ip",
        "interface",
        "remove",
        "--interface-name",
        "vmk0",
        "--netstack",
        "defaultTcpipStack",
    ],
    [
        "/bin/esxcli",
        "network",
        "ip",
        "interface",
        "remove",
        "--interface-name",
        "vmk2",
        "--netstack",
        "vmotion",
    ],
    [
        "/bin/esxcli",
        "network",
        "vswitch",
        "standard",
        "portgroup",
        "remove",
        "--portgroup-name",
        "Management Network",
        "--vswitch-name",
        "vSwitch0",
    ],
    [
        "/bin/esxcli",
        "network",
        "vswitch",
        "standard",
        "portgroup",
        "remove",
        "--portgroup-name",
        "Storage, VLAN 20",
        "--vswitch-name",
        "Storage Switch",
    ],
    [
        "/bin/esxcli",
        "network",
        "vswitch",
        "standard",
        "remove",
        "--vswitch-name",
        "vSwitch0",
    ],
    [
        "/bin/esxcli",
        "network",
        "vswitch",
        "standard",
        "remove",
        "--vswitch-name",
        "Storage Switch",
    ],
]


def register_inventory(fp, outputs):
    for command, output in zip(INVENTORY_COMMANDS, outputs):
        fp.register(command, stdout=output)


def test_cleanup_discovers_everything_before_deleting_in_dependency_order(fp):
    register_inventory(fp, INVENTORY_OUTPUT)
    for command in DELETE_COMMANDS:
        fp.register(command)
    register_inventory(fp, ["", "", ""])

    ESXHost().clean_all_network_setup()

    # Includes custom stacks, names with spaces/commas, and the final empty check.
    assert list(fp.calls) == (
        INVENTORY_COMMANDS + DELETE_COMMANDS + INVENTORY_COMMANDS[:3]
    )


def test_dry_run_reads_inventory_and_logs_without_deleting(fp, caplog):
    register_inventory(fp, INVENTORY_OUTPUT)

    with caplog.at_level(logging.INFO):
        plan = ESXHost(dry_run=True).clean_all_network_setup()

    assert plan == DELETE_COMMANDS
    assert list(fp.calls) == INVENTORY_COMMANDS
    assert "Would execute:" in caplog.text
    assert "Storage, VLAN 20" in caplog.text


@pytest.mark.parametrize(
    "empty_output",
    [
        ["", "", "", "", ""],
        ["Name,NetstackInstance,\n", "Name,VirtualSwitch,\n", "Name,\n", "", ""],
    ],
)
def test_empty_host_needs_no_deletions(fp, empty_output):
    register_inventory(fp, empty_output)
    register_inventory(fp, empty_output[:3])

    assert ESXHost().clean_all_network_setup() == []
    assert list(fp.calls) == INVENTORY_COMMANDS + INVENTORY_COMMANDS[:3]


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize(
    ("inventory_index", "output", "message"),
    [
        (3, "Name,\nDSwitch,\n", "Distributed switches"),
        (4, "WorldID,Name,\n123,Running VM,\n", "Active VM networking"),
    ],
)
def test_unsupported_networking_prevents_all_deletions(
    fp, dry_run, inventory_index, output, message
):
    outputs = INVENTORY_OUTPUT.copy()
    outputs[inventory_index] = output
    register_inventory(fp, outputs)

    with pytest.raises(RuntimeError, match=message):
        ESXHost(dry_run=dry_run).clean_all_network_setup()

    assert list(fp.calls) == INVENTORY_COMMANDS[: inventory_index + 1]


@pytest.mark.parametrize(
    ("inventory_index", "output", "error"),
    [
        (0, "Name,\nvmk0,\n", RuntimeError),
        (0, "Name,NetstackInstance,\nvmk0,,\n", RuntimeError),
        (1, "Name,VirtualSwitch,\nManagement Network\n", RuntimeError),
        (1, "Name,VirtualSwitch\nManagement Network,vSwitch0,extra\n", RuntimeError),
        (1, 'Name,VirtualSwitch\n"unclosed,vSwitch0\n', csv.Error),
        (2, "Name,\n,\n", RuntimeError),
    ],
)
def test_invalid_inventory_prevents_all_deletions(fp, inventory_index, output, error):
    outputs = INVENTORY_OUTPUT.copy()
    outputs[inventory_index] = output
    register_inventory(fp, outputs)

    with pytest.raises(error):
        ESXHost().clean_all_network_setup()

    assert list(fp.calls) == INVENTORY_COMMANDS[: inventory_index + 1]


@pytest.mark.parametrize("inventory_index", range(5))
def test_failed_discovery_prevents_all_deletions(fp, inventory_index):
    register_inventory(fp, INVENTORY_OUTPUT[:inventory_index])
    fp.register(INVENTORY_COMMANDS[inventory_index], returncode=1)

    with pytest.raises(subprocess.CalledProcessError):
        ESXHost().clean_all_network_setup()

    assert list(fp.calls) == INVENTORY_COMMANDS[: inventory_index + 1]


@pytest.mark.parametrize("deletion_index", [0, 2, 4])
def test_failed_deletion_stops_remaining_cleanup(fp, deletion_index):
    register_inventory(fp, INVENTORY_OUTPUT)
    for command in DELETE_COMMANDS[:deletion_index]:
        fp.register(command)
    fp.register(DELETE_COMMANDS[deletion_index], returncode=1)

    with pytest.raises(subprocess.CalledProcessError):
        ESXHost().clean_all_network_setup()

    assert list(fp.calls) == INVENTORY_COMMANDS + DELETE_COMMANDS[: deletion_index + 1]


@pytest.mark.parametrize("remaining_index", range(3))
def test_remaining_objects_fail_verification(fp, remaining_index):
    register_inventory(fp, INVENTORY_OUTPUT)
    for command in DELETE_COMMANDS:
        fp.register(command)
    remaining = ["", "", ""]
    remaining[remaining_index] = INVENTORY_OUTPUT[remaining_index]
    register_inventory(fp, remaining)

    with pytest.raises(RuntimeError, match="Network objects remain"):
        ESXHost().clean_all_network_setup()
