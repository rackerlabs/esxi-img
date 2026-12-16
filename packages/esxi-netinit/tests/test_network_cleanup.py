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
    )
]
INVENTORY_OUTPUT = [
    'Name,Portgroup,\nvmk0,Management Network,\nvmk2,"Storage, VLAN 20",\n',
    "Name,Virtual Switch,\nManagement Network,vSwitch0,\n"
    '"Storage, VLAN 20",Storage Switch,\n',
    "Name,\nvSwitch0,\nStorage Switch,\n",
]
DELETE_COMMANDS = [
    ["/bin/esxcfg-vmknic", "-d", "Management Network"],
    ["/bin/esxcfg-vmknic", "-d", "Storage, VLAN 20"],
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


def test_cleanup_discovers_everything_before_deleting_in_dependency_order(fp, mocker):
    register_inventory(fp, INVENTORY_OUTPUT)
    for command in DELETE_COMMANDS:
        fp.register(command)
    register_inventory(fp, ["", "", ""])

    host = ESXHost()
    delete_vmknic = mocker.spy(host, "delete_vmknic")
    portgroup_remove = mocker.spy(host, "portgroup_remove")
    destroy_vswitch = mocker.spy(host, "destroy_vswitch")

    host.clean_all_network_setup()

    # Exercise the existing helpers, CSV quoting and the final empty check.
    assert list(fp.calls) == INVENTORY_COMMANDS + DELETE_COMMANDS + INVENTORY_COMMANDS
    assert delete_vmknic.call_args_list == [
        mocker.call(portgroup_name="Management Network"),
        mocker.call(portgroup_name="Storage, VLAN 20"),
    ]
    assert portgroup_remove.call_args_list == [
        mocker.call(portgroup_name="Management Network", switch_name="vSwitch0"),
        mocker.call(portgroup_name="Storage, VLAN 20", switch_name="Storage Switch"),
    ]
    assert destroy_vswitch.call_args_list == [
        mocker.call(name="vSwitch0"),
        mocker.call(name="Storage Switch"),
    ]


def test_dry_run_reads_inventory_and_logs_without_deleting(fp, caplog):
    register_inventory(fp, INVENTORY_OUTPUT)

    with caplog.at_level(logging.INFO):
        ESXHost(dry_run=True).clean_all_network_setup()

    assert list(fp.calls) == INVENTORY_COMMANDS
    assert "Would execute:" in caplog.text
    assert "Storage, VLAN 20" in caplog.text


@pytest.mark.parametrize(
    "empty_output",
    [
        ["", "", ""],
        ["Name,Portgroup,\n", "Name,VirtualSwitch,\n", "Name,\n"],
    ],
)
def test_empty_host_needs_no_deletions(fp, empty_output):
    register_inventory(fp, empty_output)
    register_inventory(fp, empty_output)

    ESXHost().clean_all_network_setup()
    assert list(fp.calls) == INVENTORY_COMMANDS + INVENTORY_COMMANDS


@pytest.mark.parametrize(
    ("inventory_index", "output", "error"),
    [
        (0, "Name,\nvmk0,\n", RuntimeError),
        (0, "Name,Portgroup,\nvmk0,,\n", RuntimeError),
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


@pytest.mark.parametrize("inventory_index", range(3))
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
