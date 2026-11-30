# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

$CMK_VERSION = "3.0.0-beta.1"
$HKLM = "HKLM:\"

function GetEnvVar {
    param([string]$name)
    return [System.Environment]::GetEnvironmentVariable($name)
}

function Initialize {
    # These three lines are default in case not set in the agent bakery
    $script:delay = 14400
    $script:exePaths = @()
    $script:regPaths = @("Software\Microsoft\Windows\CurrentVersion\Uninstall",
        "Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Uninstall")

    $script:stateDir = GetEnvVar("MK_STATEDIR")
    $script:confDir = GetEnvVar("MK_CONFDIR")
    $script:remoteHost = GetEnvVar("REMOTE_HOST")

    # Set values from the bakery configuration file
    if ($script:confDir) {
        $confJson = Join-Path $script:confDir "mk_inventory_cfg.json"

        if (Test-Path $confJson) {
            $jsonContent = Get-Content -Path $confJson -Raw
            $config = ConvertFrom-Json -InputObject $jsonContent
            if ($config) {
                $script:delay = $config.delay
                $script:exePaths = $config.exePaths
                $script:regPaths = $config.regPaths
            }
        }
    }

    # Default values if environment variables are missing
    if (-not $script:remoteHost) {
        $script:remoteHost = "local"
    }
    # Fallback if an (old) agent does not provide the MK_STATEDIR
    if ($script:confDir -and -not $script:stateDir) {
        $script:stateDir = $script:confDir
    }
}

function CreateTimestamp {
    # Create timestamp only in case env variables are properly resolved
    # Run script without a timestamp otherwise
    if ($script:stateDir) {
        # Define timestamp file
        $timestamp = "$script:stateDir\mk_inventory.$($script:remoteHost -replace ':', '_')"

        # Check if timestamp file exists and its last modified time
        if (Test-Path $timestamp) {
            $fileDate = (Get-Item $timestamp).LastWriteTime
            # Exit if timestamp is too young
            if ($fileDate.AddSeconds($script:delay) -ge (Get-Date)) {
                return "Exiting the script because timestamp is too young."
            }
        }

        # Create new timestamp file (requires admin rights)
        try {
            New-Item -Path $timestamp -ItemType File -Force -ErrorAction Stop
        }
        catch {
            Write-Output "Failed to create timestamp: $_"
        }
    }
}

function GetTimeUntil {
    # Get the current Unix timestamp
    $epoch = [int](([datetime]::UtcNow - [datetime]'1970-01-01').TotalSeconds)
    # Add delay and 5 minutes (300 seconds)
    return $epoch + $script:delay + 300
}

# Render a timestamp with the invariant culture.
#
# In a custom .NET format string "/" and ":" are the date and time separator
# placeholders. Without an explicit culture they become the separators of the
# host locale, so 'M/d/yyyy' yields "11.26.2026" on a German host.
function FormatMkDateTime {
    param (
        [datetime]$dateTime,
        [string]$format
    )
    return $dateTime.ToString($format, [cultureinfo]::InvariantCulture)
}

function StartSection {
    param (
        [string]$name,
        [string]$sep,
        [string]$timeUntil
    )
    Write-Output "<<<${name}:sep(${sep}):persist(${timeUntil})>>>"
}

function GetWmiObject {
    param (
        [string]$strClass,
        [string[]]$arrVars
    )
    $entries = Get-CimInstance -ClassName $strClass -Namespace "root\cimv2"
    foreach ($entry in $entries) {
        $sortedProperties = $entry.PSObject.Properties |
            Where-Object { $_.Name -in $arrVars } |
            Sort-Object Name

        foreach ($property in  $sortedProperties) {
            if ($arrVars -contains $property.Name) {
                $value = $property.Value

                # Convert Date to the format expected by the parser
                if ($value -is [datetime]) {
                    $value = [System.Management.ManagementDateTimeConverter]::ToDmtfDateTime($value)
                }

                if ($value -is [array]) {
                    Write-Output("{0}: {1}" -f $property.Name, ($value -join " "))
                }
                else {
                    Write-Output("{0}: {1}" -f $property.Name, $value)
                }
            }
        }
    }
}

function GetWmiObject2 {
    param (
        [string]$ClassName,
        [string[]]$arrVars
    )
    $entries = Get-CimInstance -ClassName $ClassName -Namespace "root\cimv2"
    foreach ($entry in $entries) {
        $values = @()
        foreach ($label in $arrVars) {
            $property = $entry.PSObject.Properties[$label]
            $value = if ($property) { $property.Value } else { "" }

            # Convert Date to the format expected by the parser
            if ($value -is [datetime]) {
                $value = [System.Management.ManagementDateTimeConverter]::ToDmtfDateTime($value)
            }

            # Append Update Build Revision (UBR) to the version property
            if ($label -eq "version") {
                $ubr = (Get-ItemProperty -Path "${HKLM}SOFTWARE\Microsoft\Windows NT\CurrentVersion").UBR
                if ($ubr) {
                    $value = "$value.$ubr"
                }
            }

            $values += $value
        }
        Write-Output ($values -join "|")
    }
}

function GetNetworkAdapter {
    param (
        [string[]]$arrVars
    )
    $adapters = Get-CimInstance -ClassName "Win32_NetworkAdapter" -Namespace "root\cimv2"
    $adapterConfigs = Get-CimInstance -ClassName "Win32_NetworkAdapterConfiguration" -Namespace "root\cimv2"
    foreach ($adapter in $adapters) {
        # Only handle Adapters with a MAC address and exclude AsyncMac
        if ($adapter.ServiceName -ne "AsyncMac" -and -not [string]::IsNullOrEmpty($adapter.MACAddress)) {
            $sortedProperties = $adapter.PSObject.Properties |
                Where-Object { $_.Name -in $arrVars } |
                Sort-Object Name
            foreach ($property in $sortedProperties) {
                if ($arrVars -contains $property.Name) {
                    if ($property.Value -is [array]) {
                        Write-Output ("{0}: {1}" -f $property.Name, ($property.Value -join " "))
                    }
                    else {
                        Write-Output ("{0}: {1}" -f $property.Name, $property.Value)
                    }
                }
            }
            # Find matching network adapter configuration
            $adapterConfig = $adapterConfigs | Where-Object { $_.Description -eq $adapter.Name }
            if ($adapterConfig) {
                if ($adapterConfig.IPAddress) {
                    Write-Output ("Address: {0}" -f ($adapterConfig.IPAddress -join " "))
                }
                if ($adapterConfig.IPSubnet) {
                    Write-Output ("Subnet: {0}" -f ($adapterConfig.IPSubnet -join " "))
                }
                # Not read by the master parser any more; 2.5.0 and older still put it
                # into hardware/nwadapter. Drop once those are out of support.
                if ($adapterConfig.DefaultIPGateway) {
                    Write-Output ("DefaultGateway: {0}" -f ($adapterConfig.DefaultIPGateway -join " "))
                }
            }
        }
    }
}

function GetRouteTable {
    $adapters = Get-CimInstance -ClassName "Win32_NetworkAdapter" -Namespace "root\cimv2"
    $routes = Get-CimInstance -ClassName "Win32_IP4RouteTable" -Namespace "root\cimv2"

    $indexNames = @{}
    foreach ($adapter in $adapters) {
        $indexNames[[int]$adapter.InterfaceIndex] = $adapter.Name
    }

    $routeTypes = @{
        1 = "other"
        2 = "invalid"
        3 = "direct"
        4 = "indirect"
    }

    foreach ($route in $routes) {
        $rtType = [string]$routeTypes[[int]$route.Type]
        $rtGateway = $route.NextHop
        $rtTarget = $route.Destination
        $rtMask = $route.Mask
        $rtDevice = [string]$indexNames[[int]$route.InterfaceIndex]
        if ($rtDevice) {
            Write-Output ("{0}|{1}|{2}|{3}|{4}" -f $rtType, $rtTarget, $rtMask, $rtGateway, $rtDevice)
        }
    }

    # IPv6 routes: the mask column carries the prefix length
    foreach ($route in Get-NetRoute -AddressFamily IPv6 -ErrorAction SilentlyContinue) {
        $rtType = if ($route.NextHop -eq "::") { "direct" } else { "indirect" }
        $rtTarget, $rtPrefix = $route.DestinationPrefix -split "/"
        $rtDevice = [string]$indexNames[[int]$route.InterfaceIndex]
        if ($rtDevice) {
            Write-Output ("{0}|{1}|{2}|{3}|{4}" -f $rtType, $rtTarget, $rtPrefix, $route.NextHop, $rtDevice)
        }
    }
}

function GetSoftwareFromInstaller {
    param (
        [string[]]$fields,
        $installer = $null # For dependency injection in tests
    )
    $WI_SID_EVERYONE = "s-1-1-0"
    $WI_ALL_CONTEXTS = 7
    # Create Windows Installer COM object
    if (-not $installer) {
        $installer = New-Object -ComObject WindowsInstaller.Installer
    }

    # Try getting products using ProductsEx
    try {
        $products = $installer.ProductsEx("", $WI_SID_EVERYONE, $WI_ALL_CONTEXTS)
        $productsEx = $true
    }
    catch {
        $productsEx = $false
        try {
            $products = $installer.Products()
        }
        catch {
            Write-Output "Cannot list installed software: $_"
            return
        }
    }
    # Iterate over installed software
    foreach ($item in $products) {
        try {
            if ($productsEx) {
                # Using ProductsEx method
                $product = $item
                $productCode = $product.ProductCode
                $values = @()
                foreach ($field in $fields) {
                    $values += $product.InstallProperty($field)
                }
                Write-Output ($values -join "$([char]31)")
            }
            else {
                # Using Products method
                $productCode = $item
                $values = @()
                foreach ($field in $fields) {
                    $values += $installer.ProductInfo($productCode, $field)
                }
                Write-Output ($values -join "$([char]31)")
            }
        }
        catch {
            # Ignore errors and continue
            continue
        }
    }
}

function GetUpdates {
    Write-Output "Node,Description,HotFixID,InstalledOn"
    $computerName = (Get-CimInstance Win32_ComputerSystem).Name
    Get-HotFix | ForEach-Object {
        $installedOn = $_.InstalledOn
        if ($installedOn -is [datetime]) {
            # Remove leading zeros using 'M/d/yyyy'
            $installedOn = FormatMkDateTime $installedOn 'M/d/yyyy'
        }
        Write-Output "$computerName,$($_.Description),$($_.HotFixID),$($installedOn)"
    }
}

function EscapeRegistryPath {
    param (
        [string]$Path
    )
    return $Path -replace '([]`*\?\[""])', '`$1'
}

function GetSoftwareFromRegistry {
    $regVars = @("DisplayName", "Publisher", "InstallLocation", "PSChildName", "DisplayVersion", "EstimatedSize", "InstallDate", "Language")

    foreach ($path in $regPaths) {
        $machineHivePath = "$HKLM$path"
        if (Test-Path $machineHivePath) {
            $subkeys = Get-ChildItem -Path $machineHivePath

            foreach ($subkey in $subkeys) {
                $values = @()
                $booleanContent = $false

                foreach ($var in $regVars) {
                    $escapedRegistryPath = EscapeRegistryPath $subkey.PSPath
                    if ($var -eq "PSChildName") {
                        $value = $subkey.PSChildName
                    }
                    elseif ($var -eq "Language") {
                        $value = (Get-ItemProperty -Path $escapedRegistryPath -Name $var -ErrorAction SilentlyContinue).$var
                        if ($null -ne $value) {
                            $value = $value.ToString()
                        }
                    }
                    else {
                        $value = (Get-ItemProperty -Path $escapedRegistryPath -Name $var -ErrorAction SilentlyContinue).$var
                    }

                    if ($null -ne $value -and $value -is [string]) {
                        $values += $value.Replace(
                            # We have seen output that contains ASCII control characters.
                            # If we don't replace them, they will break the parsing later on.
                            # Replacing NUL with the empty string does not affect the output shown in the HW/SW inventory, since NUL is anyway rendered as the empty string.
                            "$([char]0)", ""
                        )
                        if ($var -ne "PSChildName") {
                            $booleanContent = $true
                        }
                    }
                    else {
                        $values += ""  # Ensure empty placeholders are present
                    }
                }

                if ($booleanContent) {
                    Write-Output ($values -join "$([char]0)")
                }
            }
        }
    }
}

function RecurseFolderForExecs {
    param (
        [string]$folderPath
    )

    # Get all files in the current folder
    Get-ChildItem -Path $folderPath -File | ForEach-Object {
        # Check if the file has an extension and if it's ".exe"
        if ($_.Extension -eq ".exe") {
            # Get file version (if available)
            $fileVersion = (Get-Item $_.FullName).VersionInfo.FileVersionRaw

            # Output file details
            $writeTime = FormatMkDateTime $_.LastWriteTime 'M/d/yyyy HH:mm:ss'
            Write-Output ("$($_.FullName)|$writeTime|$($_.Length)||$fileVersion|")
        }
    }

    # Recursively process subfolders
    Get-ChildItem -Path $folderPath -Directory | ForEach-Object {
        RecurseFolderForExecs $_.FullName
    }
}

function GetIpParametersTable {
    $addresses = Get-NetIPAddress -ErrorAction SilentlyContinue

    $items = foreach ($addr in $addresses) {
        "{0} {1} {2}" -f $addr.IPAddress, $addr.PrefixOrigin, $addr.SuffixOrigin
    }

    if ($items) {
        "Parameters: {0}" -f ($items -join ",")
    }
    else {
        "Parameters:"
    }
}

function GetSoftwareFromFilesystem {
    foreach ($path in $exePaths) {
        if (Test-Path -Path $path -PathType Container) {
            RecurseFolderForExecs $path
        }
    }
}

Initialize
$result = CreateTimestamp
if ($result -eq "Exiting the script because timestamp is too young.") {
    return
}
else {
    # other cases are irrelevant: problems with I/O, lack of STATE_DIR, etc.
    # some additional diags will be added with separate commit
}
$timeUntil = GetTimeUntil

# Processor
StartSection "win_cpuinfo" 58 $timeUntil
GetWmiObject "Win32_Processor" @("Name", "Manufacturer", "Caption", "DeviceID", "MaxClockSpeed", "AddressWidth", "L2CacheSize", "L3CacheSize", "Architecture", "NumberOfCores", "NumberOfLogicalProcessors", "CurrentVoltage", "Status")

# OS Version
StartSection "win_os" 124 $timeUntil
GetWmiObject2 "Win32_OperatingSystem" @("csname", "caption", "version", "OSArchitecture", "servicepackmajorversion", "ServicePackMinorVersion", "InstallDate")

# Memory
# StartSection "win_memory" 58 $timeUntil
# GetWmiObject "Win32_PhysicalMemory" @("BankLabel","DeviceLocator","Capacity","Manufacturer","PartNumber","SerialNumber","Speed")

# BIOS
StartSection "win_bios" 58 $timeUntil
GetWmiObject "Win32_bios" @("Manufacturer", "Name", "SerialNumber", "InstallDate", "BIOSVersion", "ListOfLanguages", "PrimaryBIOS", "ReleaseDate", "SMBIOSBIOSVersion", "SMBIOSMajorVersion", "SMBIOSMinorVersion")

# System
StartSection "win_system" 58 $timeUntil
GetWmiObject "Win32_SystemEnclosure" @("Manufacturer", "Name", "Model", "HotSwappable", "InstallDate", "PartNumber", "SerialNumber")

# ComputerSystem
StartSection "win_computersystem" 58 $timeUntil
GetWmiObject "Win32_ComputerSystem" @("Manufacturer", "Name", "Model", "InstallDate")

# ComputerSystemProduct
StartSection "win_computersystemproduct" 58 $timeUntil
GetWmiObject "Win32_ComputerSystemProduct" @("UUID")

# Hard-Disk
StartSection "win_disks" 58 $timeUntil
GetWmiObject "Win32_diskDrive" @("Manufacturer", "InterfaceType", "Model", "Name", "SerialNumber", "Size", "MediaType", "Signature")

# Graphics Adapter
StartSection "win_video" 58 $timeUntil
GetWmiObject "Win32_VideoController" @("Name", "Description", "Caption", "AdapterCompatibility", "VideoModeDescription", "VideoProcessor", "DriverVersion", "DriverDate", "MaxMemorySupported", "AdapterRAM")

# Network Adapter
StartSection "win_networkadapter" 58 $timeUntil
GetNetworkAdapter @("Name", "ServiceName", "MACAddress", "AdapterType", "DeviceID", "NetworkAddresses", "Speed")
# Network Adapter Parameters IP address, prefix, suffix, etc.
GetIpParametersTable

# Route Table
StartSection "win_ip_r" 124 $timeUntil
GetRouteTable

# Installed Software
StartSection "win_wmi_software" 31 $timeUntil
GetSoftwareFromInstaller @("ProductName", "Publisher", "VersionString", "InstallDate", "Language")

# Windows Updates
StartSection "win_wmi_updates" 44 $timeUntil
GetUpdates

# Search Registry
StartSection "win_reg_uninstall" 0 $timeUntil
GetSoftwareFromRegistry

# Search exes
StartSection "win_exefiles" 124 $timeUntil
GetSoftwareFromFilesystem
