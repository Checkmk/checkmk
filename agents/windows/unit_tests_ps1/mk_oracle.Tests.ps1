# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# Read during discovery, because -Skip is evaluated before BeforeAll runs. The
# ACE walk resolves every entry through NTAccount, which exists on Windows only.
$script:OFF_WINDOWS = [System.Environment]::OSVersion.Platform -ne [System.PlatformID]::Win32NT

BeforeAll {
    $scriptPath = Join-Path $PSScriptRoot "..\plugins\mk_oracle.ps1"
    try {
        . $scriptPath
    }
    catch {
        # The plugin's top level queries the Oracle services and resizes the
        # console buffer, and neither is available under the test runner. Every
        # function and list below is defined before that point, so the suite
        # can carry on. The error is kept because any other cause leaves the
        # plugin partly loaded, and the tests then fail as if the guard itself
        # were wrong.
        $script:LOAD_ERROR = $_
    }

    $script:LOCAL_ADMINS = @(
        [PSCustomObject]@{ Name = "MYPC\LocalAdmin" }
    )
    $script:TRUSTED_INSTALLER_SID = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
}
Context "mk_oracle.ps1 security check" {

    Describe "Plugin load" {
        It "Should define the guard functions and the trusted SIDs" {
            Get-Command Test-TrustedPrincipal -ErrorAction SilentlyContinue |
                Should -Not -BeNullOrEmpty -Because "dot-sourcing reported: $script:LOAD_ERROR"
            $ADMIN_SIDS |
                Should -Not -BeNullOrEmpty -Because "dot-sourcing reported: $script:LOAD_ERROR"
        }
    }

    Describe "Test-DomainSid Function" {
        It "Should accept <sid>" -ForEach @(
            @{ sid = "S-1-5-21-1111111111-2222222222-3333333333-512" } # Domain Admins
            @{ sid = "S-1-5-21-1111111111-2222222222-3333333333-519" } # Enterprise Admins
            @{ sid = "S-1-5-21-1-2-3-512" }
        ) {
            Test-DomainSid $sid | Should -BeTrue
        }

        It "Should reject <sid>" -ForEach @(
            # An unanchored pattern accepts these, but they are ordinary users.
            @{ sid = "S-1-5-21-1111111111-2222222222-3333333333-5120" }
            @{ sid = "S-1-5-21-1111111111-2222222222-3333333333-5121" }
            @{ sid = "S-1-5-21-1111111111-2222222222-3333333333-5199" }
            @{ sid = "S-1-5-21-1111111111-2222222222-3333333333-51234" }
            @{ sid = "S-1-5-21-1111111111-2222222222-3333333333-512999" }
            # The RID has to be the last component, not an interior one.
            @{ sid = "S-1-5-21-512-2222222222-3333333333-1001" }
            # A domain SID has exactly three subauthorities before the RID.
            @{ sid = "S-1-5-32-512" }
            @{ sid = "S-1-5-21-1-2-512" }
            @{ sid = "S-1-5-21-1-2-3-4-512" }
            @{ sid = "S-1-5-21-1111111111-2222222222-3333333333-1512" }
            @{ sid = "S-1-5-21-1111111111-2222222222-3333333333-513" }
            @{ sid = "" }
        ) {
            Test-DomainSid $sid | Should -BeFalse
        }
    }

    Describe "Test-TrustedPrincipal Function" {
        It "Should trust the well known SID <sid>" -ForEach @(
            @{ sid = "S-1-5-18" } # SYSTEM
            @{ sid = "S-1-5-32-544" } # Administrators
        ) {
            Test-TrustedPrincipal $sid "" $script:LOCAL_ADMINS | Should -BeTrue
        }

        It "Should trust TrustedInstaller, which owns 'Program Files'" {
            Test-TrustedPrincipal $script:TRUSTED_INSTALLER_SID "" $script:LOCAL_ADMINS |
                Should -BeTrue
        }

        It "Should trust a domain admin" {
            Test-TrustedPrincipal "S-1-5-21-1-2-3-512" "DOMAIN\SomeUser" $script:LOCAL_ADMINS |
                Should -BeTrue
        }

        It "Should trust a member of the local Administrators group" {
            Test-TrustedPrincipal "S-1-5-21-1-2-3-1001" "MYPC\LocalAdmin" $script:LOCAL_ADMINS |
                Should -BeTrue
        }

        It "Should trust a configured safe entry" {
            $CURRENT_SAFE_ENTRIES = @("DOMAIN\DbInstaller")
            Test-TrustedPrincipal "S-1-5-21-1-2-3-1002" "DOMAIN\DbInstaller" $script:LOCAL_ADMINS |
                Should -BeTrue
        }

        It "Should reject an unrelated user" {
            Test-TrustedPrincipal "S-1-5-21-1-2-3-1003" "MYPC\Attacker" $script:LOCAL_ADMINS |
                Should -BeFalse
        }

        It "Should reject a user whose RID only starts with 512" {
            Test-TrustedPrincipal "S-1-5-21-1-2-3-5120" "DOMAIN\SomeUser" $script:LOCAL_ADMINS |
                Should -BeFalse
        }

        It "Should reject an untrusted SID that does not resolve to a name" {
            Test-TrustedPrincipal "S-1-5-21-1-2-3-1004" "" $script:LOCAL_ADMINS | Should -BeFalse
        }
    }

    Describe "Invoke-SafetyCheck owner check" {
        BeforeAll {
            # Test doubles for the two commands the check calls. Plain functions
            # rather than Pester mocks, so that these cases also run where
            # Get-Acl and Get-LocalGroupMember do not exist.
            function Get-Acl {
                [CmdletBinding()]
                param([Parameter(Position = 0)][string]$Path)
                if ($script:ACL_THROWS) {
                    throw "Attempted to perform an unauthorized operation."
                }
                $script:ACL_DOUBLE
            }

            function Get-LocalGroupMember {
                param([string]$SID)
                $script:LOCAL_ADMINS
            }

            # The check reads three things from the owner: whether it is null,
            # Translate(...).Value and .Value. A real SecurityIdentifier cannot
            # be constructed outside Windows, so stand in for one. An empty
            # $owner_name makes Translate throw, as it does for a SID that
            # resolves to no account.
            function New-AclDouble([string]$owner_sid, [string]$owner_name, $access = @()) {
                $owner = $null
                if ($owner_sid) {
                    $owner = [PSCustomObject]@{ Value = $owner_sid }
                    Add-Member -InputObject $owner -MemberType ScriptMethod -Name Translate -Value ({
                            if (-not $owner_name) {
                                throw "Some or all identity references could not be translated."
                            }
                            [PSCustomObject]@{ Value = $owner_name }
                        }).GetNewClosure()
                }
                $acl = [PSCustomObject]@{ Access = $access }
                Add-Member -InputObject $acl -MemberType ScriptMethod -Name GetOwner -Value ({
                        $owner
                    }).GetNewClosure() -PassThru
            }

            $script:CHECKED_FILE = (New-TemporaryFile).FullName
        }

        BeforeEach {
            $script:ACL_THROWS = $false
            $script:ACL_DOUBLE = $null
        }

        AfterAll {
            if ($script:CHECKED_FILE) {
                Remove-Item $script:CHECKED_FILE -Force -ErrorAction SilentlyContinue
            }
        }

        It "Should return nothing for a file that does not exist" {
            $missing = Join-Path ([System.IO.Path]::GetTempPath()) "no-oracle-binary-$([guid]::NewGuid()).exe"
            Invoke-SafetyCheck $missing | Should -BeNullOrEmpty
        }

        It "Should accept a file owned by <owner>" -ForEach @(
            @{ owner = "SYSTEM"; sid = "S-1-5-18" }
            @{ owner = "Administrators"; sid = "S-1-5-32-544" }
            @{ owner = "TrustedInstaller"
                sid  = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
            }
            @{ owner = "Domain Admins"; sid = "S-1-5-21-1-2-3-512" }
        ) {
            $script:ACL_DOUBLE = New-AclDouble $sid ""
            Invoke-SafetyCheck $script:CHECKED_FILE | Should -BeNullOrEmpty
        }

        It "Should accept an owner that is a member of the local Administrators group" {
            $script:ACL_DOUBLE = New-AclDouble "S-1-5-21-1-2-3-1001" "MYPC\LocalAdmin"
            Invoke-SafetyCheck $script:CHECKED_FILE | Should -BeNullOrEmpty
        }

        It "Should reject an owner that is an ordinary account" {
            $script:ACL_DOUBLE = New-AclDouble "S-1-5-21-1-2-3-1003" "MYPC\Attacker"
            Invoke-SafetyCheck $script:CHECKED_FILE |
                Should -Match ([regex]::Escape("MYPC\Attacker owns"))
        }

        It "Should reject an owner whose RID only starts with 512" {
            $script:ACL_DOUBLE = New-AclDouble "S-1-5-21-1-2-3-5120" "DOMAIN\SomeUser"
            Invoke-SafetyCheck $script:CHECKED_FILE |
                Should -Match ([regex]::Escape("DOMAIN\SomeUser owns"))
        }

        It "Should name the SID when the owner does not resolve to an account" {
            $script:ACL_DOUBLE = New-AclDouble "S-1-5-21-1-2-3-1004" ""
            $result = Invoke-SafetyCheck $script:CHECKED_FILE
            $result | Should -Match "S-1-5-21-1-2-3-1004 owns"
            $result | Should -Match "implicitly holds WRITE_DAC"
        }

        It "Should reject a file without an owner" {
            $script:ACL_DOUBLE = New-AclDouble "" ""
            Invoke-SafetyCheck $script:CHECKED_FILE | Should -Match "missing or invalid"
        }

        It "Should report a failure to read the ACL" {
            $script:ACL_THROWS = $true
            Invoke-SafetyCheck $script:CHECKED_FILE | Should -Match "during check"
        }

        It "Should report one message for a rejected owner" {
            $script:ACL_DOUBLE = New-AclDouble "S-1-5-21-1-2-3-1003" "MYPC\Attacker"
            # Count, not BeOfType: a pipeline unrolls a collection of strings
            # and the assertion then passes for every element.
            @(Invoke-SafetyCheck $script:CHECKED_FILE).Count | Should -Be 1
        }

        It "Should accept an access control entry of a trusted principal" -Skip:$script:OFF_WINDOWS {
            $script:ACL_DOUBLE = New-AclDouble "S-1-5-18" "" @(
                [PSCustomObject]@{ IdentityReference = "BUILTIN\Administrators"
                    FileSystemRights                 = "FullControl"
                }
            )
            Invoke-SafetyCheck $script:CHECKED_FILE | Should -BeNullOrEmpty
        }

        It "Should report the first forbidden right of an untrusted entry, once" -Skip:$script:OFF_WINDOWS {
            $script:ACL_DOUBLE = New-AclDouble "S-1-5-18" "" @(
                [PSCustomObject]@{ IdentityReference = "Everyone"; FileSystemRights = "Modify, Write" }
            )
            $result = Invoke-SafetyCheck $script:CHECKED_FILE
            @($result).Count | Should -Be 1
            $result | Should -Match "Everyone has 'Modify' access permissions"
        }
    }
}
