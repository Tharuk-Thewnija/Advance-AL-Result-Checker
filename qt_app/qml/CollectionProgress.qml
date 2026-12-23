import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Card {
    id: panel
    required property var controller
    required property bool compact
    padding: compact ? 14 : 18

    readonly property string outcome: controller.progressState
    readonly property bool live: outcome === "Running"
    readonly property bool busy: live || ["Loading", "Checking", "Exporting"].includes(outcome)
    readonly property bool trouble: ["Error", "With errors"].includes(outcome)
    readonly property bool attention: ["Paused", "Pausing", "Stopping", "Stopped", "Needs review", "Partial export"].includes(outcome)
    readonly property bool finished: ["Finished", "Exported"].includes(outcome)
    readonly property int waitTime: controller.secondsSinceSave < 0 ? controller.elapsedSeconds : controller.secondsSinceSave
    readonly property bool longWait: live && controller.captchaMode === "Automatic" && waitTime >= 30
    readonly property color tone: trouble ? theme.danger
        : attention || longWait ? (theme.dark ? theme.warn : theme.skipInk)
        : live || finished ? (theme.dark ? theme.success : theme.exportFill) : theme.accentInk

    function duration(seconds) {
        const hours = Math.floor(seconds / 3600)
        const minutes = Math.floor(seconds / 60) % 60
        return (hours ? hours + ":" : "") + String(minutes).padStart(2, "0")
            + ":" + String(seconds % 60).padStart(2, "0")
    }

    ColumnLayout {
        width: parent.width
        spacing: panel.compact ? 7 : 10
        RowLayout {
            Layout.fillWidth: true
            Text {
                text: controller.mockMode ? "MOCK COLLECTION" : "COLLECTION PROGRESS"
                Layout.fillWidth: true
                color: theme.accentInk
                font.pixelSize: 11
                font.bold: true
                font.letterSpacing: 0.7
            }
            Rectangle {
                implicitWidth: stateLabel.implicitWidth + 36
                implicitHeight: 25
                radius: 13
                color: Qt.alpha(panel.tone, theme.dark ? 0.12 : 0.09)
                Row {
                    anchors.centerIn: parent
                    spacing: 7
                    Rectangle {
                        width: 7; height: 7; radius: 4
                        anchors.verticalCenter: parent.verticalCenter
                        color: panel.tone
                    }
                    Text {
                        id: stateLabel
                        text: panel.longWait ? "Waiting" : panel.outcome
                        font.pixelSize: 12; font.weight: Font.DemiBold
                        color: panel.tone
                    }
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            Text {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: controller.progressRows + " / " + controller.progressTotal
                      + (controller.retryProgress ? " this run" : " students")
                color: theme.ink
                font.pixelSize: panel.compact ? 23 : 27
                font.bold: true
                fontSizeMode: Text.HorizontalFit
                minimumPixelSize: 14
            }
            Text {
                text: progress.value > 0 && progress.value < 0.01 ? "<1%"
                      : Math.floor(progress.value * 100 + 0.000001) + "%"
                color: panel.trouble || panel.attention || panel.finished ? panel.tone : theme.accentInk
                font.pixelSize: panel.compact ? 20 : 23
                font.bold: true
            }
        }
        ProgressBar {
            id: progress
            objectName: "collectionProgress"
            Layout.fillWidth: true
            Layout.preferredHeight: panel.compact ? 13 : 16
            padding: 0
            value: controller.progressTotal ? controller.progressRows / controller.progressTotal : 0
            Accessible.name: controller.retryProgress ? "Current run progress" : "Student collection progress"
            background: Rectangle {
                radius: height / 2
                color: theme.dark ? "#323249" : "#DFE3F3"
                border.color: theme.dark ? "#43435B" : "#D0D6E9"
            }
            contentItem: Item {
                Rectangle {
                    width: progress.visualPosition * parent.width
                    height: parent.height
                    radius: height / 2
                    color: panel.finished ? theme.success : theme.dark ? "#917AFF" : theme.accent
                    Behavior on width { enabled: panel.live; NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
                }
                // The moving highlight shows activity. The solid fill only follows saved rows.
                Item {
                    anchors.fill: parent
                    anchors.margins: 2
                    clip: true
                    Rectangle {
                        id: sweep
                        objectName: "activitySweep"
                        visible: panel.busy
                        width: Math.min(155, parent.width * 0.36)
                        height: parent.height
                        radius: height / 2
                        gradient: Gradient {
                            orientation: Gradient.Horizontal
                            GradientStop { position: 0; color: "transparent" }
                            GradientStop { position: .55; color: theme.dark ? "#B2C4B9FF" : "#978D7AFF" }
                            GradientStop { position: 1; color: "transparent" }
                        }
                        NumberAnimation on x {
                            from: -sweep.width
                            to: sweep.parent.width
                            duration: 1850
                            loops: Animation.Infinite
                            running: panel.busy && panel.visible
                        }
                    }
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true
            visible: controller.progressTotal > 0
            spacing: 6
            Text {
                text: (controller.progressTotal - controller.progressRows) + " remaining"
                font.pixelSize: 12; color: theme.muted
            }
            Text {
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
                text: !panel.live ? "" : controller.secondsSinceSave < 0
                      ? "Awaiting first save" : "Last save " + controller.secondsSinceSave + "s ago"
                color: panel.longWait ? panel.tone : theme.muted
                font.pixelSize: 12
            }
            Text {
                text: "Elapsed " + panel.duration(controller.elapsedSeconds)
                font.pixelSize: 12; color: theme.muted
            }
        }
        RowLayout {
            Layout.fillWidth: true
            uniformCellSizes: true
            spacing: 6
            Repeater {
                model: ["Completed", "Review", "Skipped", "Errors"]
                delegate: Rectangle {
                    id: tile
                    objectName: "outcomeTile"
                    required property string modelData
                    required property int index
                    readonly property color tint: [theme.dark ? theme.success : theme.exportFill,
                        theme.dark ? theme.warn : theme.skipInk, theme.infoInk, theme.danger][index]
                    Layout.fillWidth: true
                    Layout.preferredWidth: 1
                    implicitHeight: panel.compact ? 52 : 62
                    radius: 10
                    color: theme.surface
                    border.color: theme.line
                    Column {
                        anchors.centerIn: parent
                        spacing: panel.compact ? 1 : 3
                        Row {
                            objectName: "outcomeLabel"
                            anchors.horizontalCenter: parent.horizontalCenter
                            spacing: 5
                            Rectangle {
                                anchors.verticalCenter: parent.verticalCenter
                                width: 6; height: 6; radius: 3; color: tile.tint
                            }
                            Text {
                                text: tile.modelData; color: tile.tint
                                font.pixelSize: 11; font.weight: Font.DemiBold
                            }
                        }
                        Text {
                            objectName: "outcomeCount"
                            anchors.horizontalCenter: parent.horizontalCenter
                            text: [controller.completed, controller.review, controller.skipped, controller.failed][tile.index]
                            color: theme.ink
                            font.pixelSize: panel.compact ? 18 : 20
                            font.bold: true
                        }
                    }
                }
            }
        }
        Text {
            Layout.fillWidth: true
            text: controller.status
            textFormat: Text.PlainText
            color: panel.trouble || panel.attention ? panel.tone : panel.live ? theme.ink : theme.muted
            font.pixelSize: 12
            wrapMode: Text.WordWrap
            maximumLineCount: panel.compact ? 3 : 4
            elide: Text.ElideRight
        }
        Rectangle {
            visible: controller.phase === "collecting"
            Layout.fillWidth: true
            implicitHeight: panel.compact ? 28 : 34
            radius: 9; color: theme.surface; border.color: theme.line
            Text {
                anchors.fill: parent
                anchors.leftMargin: 10; anchors.rightMargin: 10
                text: controller.currentStudent
                textFormat: Text.PlainText
                verticalAlignment: Text.AlignVCenter
                elide: Text.ElideRight
                font.pixelSize: 12; color: theme.muted
            }
        }
        Text {
            objectName: "performanceSummary"
            visible: controller.phase === "idle" && controller.performanceText.length > 0
                     && !(panel.compact && controller.canRetryPendingManually)
            Layout.fillWidth: true
            text: controller.performanceText
            font.pixelSize: 11
            color: theme.accentInk
            elide: Text.ElideRight
        }
    }
}
