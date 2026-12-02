<#
.SYNOPSIS
    All-in-one file/folder picker for batch scripts. Prints the chosen path,
    or "cancelled" (exit code 1) if the user backs out.

.EXAMPLES
    SelectPath.ps1 -Type File   -Operation Open -FileType dd        # pick an existing .dd file
    SelectPath.ps1 -Type File   -Operation Save -FileType dd,img    # choose a new file name
    SelectPath.ps1 -Type Folder -Operation Open                     # pick an existing folder
    SelectPath.ps1 -Type Folder -Operation Save                     # pick or create a folder
    SelectPath.ps1 -FileType dd                                     # legacy: File + Save
    SelectPath.ps1                                                  # legacy: Folder
#>
param(
    [ValidateSet("File", "Folder")]
    [string]$Type,

    [ValidateSet("Open", "Load", "Save")]
    [string]$Operation = "Save",

    [string[]]$FileType,

    [string]$Title,

    [string]$InitialDirectory
)

Add-Type -AssemblyName System.Windows.Forms

# Default Type: File if extensions were given, otherwise Folder (matches the old behaviour)
if (-not $Type) {
    $Type = if ($FileType -and $FileType.Count -gt 0) { "File" } else { "Folder" }
}
$isSave = ($Operation -eq "Save")

# Invisible topmost owner window so the dialog doesn't open behind the console
$owner = New-Object System.Windows.Forms.Form -Property @{
    TopMost       = $true
    ShowInTaskbar = $false
    WindowState   = "Minimized"
}

try {
    if ($Type -eq "File") {
        if ($isSave) {
            $dialog = New-Object System.Windows.Forms.SaveFileDialog
            $dialog.OverwritePrompt = $true
            $dialog.AddExtension    = $true
        } else {
            $dialog = New-Object System.Windows.Forms.OpenFileDialog
            $dialog.CheckFileExists = $true
            $dialog.Multiselect     = $false
        }

        # Build the filter; accept "dd", ".dd" or "*.dd"
        $filters = @()
        foreach ($ext in $FileType) {
            $clean = $ext.TrimStart('*').TrimStart('.')
            if ($clean) { $filters += "$clean files (*.$clean)|*.$clean" }
        }
        $filters += "All files (*.*)|*.*"
        $dialog.Filter = $filters -join "|"

        if ($Title)            { $dialog.Title = $Title }
        if ($InitialDirectory) { $dialog.InitialDirectory = $InitialDirectory }

        $result   = $dialog.ShowDialog($owner)
        $selected = $dialog.FileName
    }
    else {
        $dialog = New-Object System.Windows.Forms.FolderBrowserDialog
        # Save mode lets the user create a new folder; Open mode only picks existing ones
        $dialog.ShowNewFolderButton = $isSave
        $dialog.Description = if ($Title) { $Title }
                              elseif ($isSave) { "Select or create a folder" }
                              else { "Select an existing folder" }
        if ($InitialDirectory) { $dialog.SelectedPath = $InitialDirectory }

        $result   = $dialog.ShowDialog($owner)
        $selected = $dialog.SelectedPath
    }

    if ($result -eq [System.Windows.Forms.DialogResult]::OK -and $selected) {
        Write-Output $selected
        exit 0
    } else {
        Write-Output "cancelled"
        exit 1
    }
}
finally {
    $owner.Dispose()
}
