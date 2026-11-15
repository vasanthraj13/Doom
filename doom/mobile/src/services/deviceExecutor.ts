import * as Linking from 'expo-linking';
import * as Notifications from 'expo-notifications';
import * as Haptics from 'expo-haptics';

export interface DeviceDispatchCommand {
  id: string;
  actionType:
    | 'make_phone_call'
    | 'send_message'
    | 'set_alarm'
    | 'system_timer'
    | 'open_app'
    | 'device_setting'
    | 'clipboard_copy'
    | 'focus_mode';
  targetDevice: 'mobile' | 'laptop' | 'active';
  target: string;
  payloadSummary: string;
  deepLinkUri?: string;
  scheduledAtIso?: string;
}

const SAFE_SCHEMES = /^(https?:|tel:|sms:|mailto:|whatsapp:|swiggy:|zomato:)/i;

Notifications.setNotificationHandler({
  handleNotification: async () => ({
    shouldShowAlert: true,
    shouldPlaySound: true,
    shouldSetBadge: false,
    shouldShowBanner: true,
    shouldShowList: true,
  }),
});

export async function executeDeviceCommand(
  cmd: DeviceDispatchCommand
): Promise<string> {
  await Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success).catch(
    () => {}
  );

  if (cmd.actionType === 'set_alarm' || cmd.actionType === 'system_timer') {
    const perm = await Notifications.requestPermissionsAsync();
    if (!perm.granted) {
      return 'Notification permission needed to ring alarms.';
    }

    const triggerMs = cmd.scheduledAtIso ? Date.parse(cmd.scheduledAtIso) : NaN;
    const delaySeconds = Number.isFinite(triggerMs)
      ? Math.max(1, Math.round((triggerMs - Date.now()) / 1000))
      : 5;

    await Notifications.scheduleNotificationAsync({
      content: {
        title: cmd.actionType === 'set_alarm' ? 'DOOM Alarm' : 'DOOM Timer',
        body: cmd.target || cmd.payloadSummary,
        sound: true,
      },
      trigger: {
        type: Notifications.SchedulableTriggerInputTypes.TIME_INTERVAL,
        seconds: delaySeconds,
      },
    });
    return cmd.payloadSummary;
  }

  if (
    (cmd.actionType === 'make_phone_call' ||
      cmd.actionType === 'send_message' ||
      cmd.actionType === 'open_app') &&
    cmd.deepLinkUri &&
    SAFE_SCHEMES.test(cmd.deepLinkUri.trim())
  ) {
    const uri = cmd.deepLinkUri.trim();
    const canOpen = await Linking.canOpenURL(uri).catch(() => true);
    if (canOpen) {
      await Linking.openURL(uri);
    }
    return cmd.payloadSummary;
  }

  return cmd.payloadSummary || cmd.target;
}
