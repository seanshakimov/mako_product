// Mako Helper: the small signed app that owns Mako's macOS permissions.
//
// It talks to Calendar and Reminders through EventKit, posts notifications, and launches the
// Python planner as its child process, so macOS asks for Full Disk Access, Calendars and
// Reminders once, for "Mako Helper", instead of for whichever terminal started it.
//
// Every command prints one JSON object on stdout (or to --out <file>) and exits 0, or prints
// {"error": "..."} and exits 1.
//
//   mako-helper auth
//   mako-helper status
//   mako-helper fda-check
//   mako-helper list --from <ISO> --to <ISO>
//   mako-helper add-event      < {"title","start","end"?,"allDay"?,"location"?,"notes"?}
//   mako-helper add-reminder   < {"title","due","allDay"?,"alertMinutes"?,"notes"?}
//   mako-helper update         < {"kind":"event"|"reminder","id","start"?,"end"?,"due"?,"notes"?}
//   mako-helper delete --kind event|reminder --id <id>
//   mako-helper notify --title <t> --body <b>
//   mako-helper run -- <executable> [args...]

import EventKit
import Foundation
import UserNotifications

let MAKO_NAME = "Mako"
let store = EKEventStore()

// MARK: - output

var outPath: String? = nil

func emit(_ obj: Any, code: Int32 = 0) -> Never {
    let data = (try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys])) ?? Data("{}".utf8)
    if let p = outPath {
        FileManager.default.createFile(atPath: p, contents: data + Data("\n".utf8))
    } else {
        FileHandle.standardOutput.write(data + Data("\n".utf8))
    }
    exit(code)
}

func fail(_ msg: String) -> Never { emit(["error": msg], code: 1) }

// MARK: - dates

let isoFull: ISO8601DateFormatter = {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime]
    return f
}()

func parseDate(_ s: String?) -> Date? {
    guard let s = s, !s.isEmpty else { return nil }
    if let d = isoFull.date(from: s) { return d }
    // local wall-clock times without an offset, e.g. 2026-12-04T13:00:00 or 2026-12-04
    let f = DateFormatter()
    f.locale = Locale(identifier: "en_US_POSIX")
    f.timeZone = TimeZone.current
    for fmt in ["yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd'T'HH:mm", "yyyy-MM-dd"] {
        f.dateFormat = fmt
        if let d = f.date(from: s) { return d }
    }
    return nil
}

func iso(_ d: Date?) -> Any { d.map { isoFull.string(from: $0) } ?? NSNull() }

// MARK: - arguments

var args = Array(CommandLine.arguments.dropFirst())
if let i = args.firstIndex(of: "--out"), i + 1 < args.count {
    outPath = args[i + 1]
    args.removeSubrange(i...(i + 1))
}
func opt(_ name: String) -> String? {
    guard let i = args.firstIndex(of: name), i + 1 < args.count else { return nil }
    return args[i + 1]
}
func readJSONInput() -> [String: Any] {
    let data = FileHandle.standardInput.readDataToEndOfFile()
    guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { fail("expected a JSON object on stdin") }
    return obj
}

// MARK: - permissions

func waitFor<T>(_ body: (@escaping (T) -> Void) -> Void) -> T {
    let sem = DispatchSemaphore(value: 0)
    var result: T!
    body { r in result = r; sem.signal() }
    sem.wait()
    return result
}

func statusName(_ s: EKAuthorizationStatus) -> String {
    switch s {
    case .fullAccess: return "full"
    case .writeOnly: return "write_only"
    case .denied: return "denied"
    case .restricted: return "restricted"
    case .notDetermined: return "not_determined"
    @unknown default: return "unknown"
    }
}

func fdaGranted() -> Bool {
    // chat.db is protected by Full Disk Access; being able to open it means access was granted.
    let path = NSHomeDirectory() + "/Library/Messages/chat.db"
    guard let h = FileHandle(forReadingAtPath: path) else { return false }
    h.closeFile()
    return true
}

func requireEvents() {
    if EKEventStore.authorizationStatus(for: .event) != .fullAccess { fail("calendar access not granted: run `mako setup`") }
}
func requireReminders() {
    if EKEventStore.authorizationStatus(for: .reminder) != .fullAccess { fail("reminders access not granted: run `mako setup`") }
}

// MARK: - Mako's own calendar and list

func makoCalendar(for type: EKEntityType) throws -> EKCalendar {
    if let c = store.calendars(for: type).first(where: { $0.title == MAKO_NAME && $0.allowsContentModifications }) { return c }
    let source: EKSource? = type == .event
        ? (store.defaultCalendarForNewEvents?.source ?? store.sources.first { $0.sourceType == .local })
        : (store.defaultCalendarForNewReminders()?.source ?? store.sources.first { $0.sourceType == .local })
    guard let src = source else { throw NSError(domain: "mako", code: 1, userInfo: [NSLocalizedDescriptionKey: "no calendar account to create the Mako \(type == .event ? "calendar" : "list") in"]) }
    let cal = EKCalendar(for: type, eventStore: store)
    cal.title = MAKO_NAME
    cal.source = src
    cal.cgColor = CGColor(red: 0.416, green: 0.298, blue: 1.0, alpha: 1)  // Mako violet #6a4cff
    try store.saveCalendar(cal, commit: true)
    return cal
}

func eventJSON(_ e: EKEvent) -> [String: Any] {
    ["id": e.calendarItemIdentifier, "title": e.title ?? "", "start": iso(e.startDate), "end": iso(e.endDate),
     "allDay": e.isAllDay, "calendar": e.calendar?.title ?? "", "location": e.location ?? ""]
}
func reminderJSON(_ r: EKReminder) -> [String: Any] {
    let due = r.dueDateComponents.flatMap { Calendar.current.date(from: $0) }
    return ["id": r.calendarItemIdentifier, "title": r.title ?? "", "due": iso(due), "completed": r.isCompleted,
            "list": r.calendar?.title ?? ""]
}

func dueComponents(_ d: Date, allDay: Bool) -> DateComponents {
    let units: Set<Calendar.Component> = allDay ? [.year, .month, .day] : [.year, .month, .day, .hour, .minute]
    var c = Calendar.current.dateComponents(units, from: d)
    c.timeZone = allDay ? nil : TimeZone.current
    return c
}

// MARK: - commands

guard let cmd = args.first else { fail("usage: mako-helper <auth|status|fda-check|list|add-event|add-reminder|update|delete|notify|run>") }

switch cmd {

case "auth":
    let ev: Bool = waitFor { done in store.requestFullAccessToEvents { ok, _ in done(ok) } }
    let rem: Bool = waitFor { done in store.requestFullAccessToReminders { ok, _ in done(ok) } }
    let note: Bool = waitFor { done in
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { ok, _ in done(ok) }
    }
    emit(["calendar": ev, "reminders": rem, "notifications": note, "fullDiskAccess": fdaGranted()])

case "status":
    emit(["calendar": statusName(EKEventStore.authorizationStatus(for: .event)),
          "reminders": statusName(EKEventStore.authorizationStatus(for: .reminder)),
          "fullDiskAccess": fdaGranted()])

case "fda-check":
    emit(["fullDiskAccess": fdaGranted()])

case "list":
    guard let from = parseDate(opt("--from")), let to = parseDate(opt("--to")) else { fail("list needs --from and --to") }
    var out: [String: Any] = [:]
    if EKEventStore.authorizationStatus(for: .event) == .fullAccess {
        let pred = store.predicateForEvents(withStart: from, end: to, calendars: nil)
        out["events"] = store.events(matching: pred).map(eventJSON)
    } else { out["events"] = NSNull() }
    if EKEventStore.authorizationStatus(for: .reminder) == .fullAccess {
        let p1 = store.predicateForIncompleteReminders(withDueDateStarting: from, ending: to, calendars: nil)
        let rs: [EKReminder] = waitFor { done in store.fetchReminders(matching: p1) { done($0 ?? []) } }
        out["reminders"] = rs.map(reminderJSON)
    } else { out["reminders"] = NSNull() }
    emit(out)

case "add-event":
    requireEvents()
    let j = readJSONInput()
    guard let title = j["title"] as? String, let start = parseDate(j["start"] as? String) else { fail("add-event needs title and start") }
    let allDay = (j["allDay"] as? Bool) ?? false
    let e = EKEvent(eventStore: store)
    e.title = title
    e.startDate = start
    e.endDate = parseDate(j["end"] as? String) ?? start.addingTimeInterval(allDay ? 86_400 : 3_600)
    e.isAllDay = allDay
    e.location = j["location"] as? String
    e.notes = j["notes"] as? String
    do {
        e.calendar = try makoCalendar(for: .event)
        try store.save(e, span: .thisEvent, commit: true)
    } catch { fail(error.localizedDescription) }
    emit(["id": e.calendarItemIdentifier])

case "add-reminder":
    requireReminders()
    let j = readJSONInput()
    guard let title = j["title"] as? String, let due = parseDate(j["due"] as? String) else { fail("add-reminder needs title and due") }
    let allDay = (j["allDay"] as? Bool) ?? false
    let r = EKReminder(eventStore: store)
    r.title = title
    r.notes = j["notes"] as? String
    r.dueDateComponents = dueComponents(due, allDay: allDay)
    let alertMinutes = (j["alertMinutes"] as? Double) ?? 60
    if allDay {
        // all-day: remind at 9am that day
        var c = Calendar.current.dateComponents([.year, .month, .day], from: due)
        c.hour = 9
        if let nine = Calendar.current.date(from: c) { r.addAlarm(EKAlarm(absoluteDate: nine)) }
    } else {
        r.addAlarm(EKAlarm(absoluteDate: due.addingTimeInterval(-alertMinutes * 60)))
    }
    do {
        r.calendar = try makoCalendar(for: .reminder)
        try store.save(r, commit: true)
    } catch { fail(error.localizedDescription) }
    emit(["id": r.calendarItemIdentifier])

case "update":
    let j = readJSONInput()
    guard let kind = j["kind"] as? String, let id = j["id"] as? String else { fail("update needs kind and id") }
    guard let item = store.calendarItem(withIdentifier: id) else { fail("no item with that id (it may have been deleted)") }
    do {
        if kind == "event", let e = item as? EKEvent {
            requireEvents()
            if let s = parseDate(j["start"] as? String) {
                let length = e.endDate.timeIntervalSince(e.startDate)
                e.startDate = s
                e.endDate = parseDate(j["end"] as? String) ?? s.addingTimeInterval(length)
            }
            if let n = j["notes"] as? String { e.notes = n }
            try store.save(e, span: .thisEvent, commit: true)
        } else if kind == "reminder", let r = item as? EKReminder {
            requireReminders()
            if let d = parseDate(j["due"] as? String) {
                r.dueDateComponents = dueComponents(d, allDay: (j["allDay"] as? Bool) ?? false)
                r.alarms?.forEach { r.removeAlarm($0) }
                r.addAlarm(EKAlarm(absoluteDate: d.addingTimeInterval(-((j["alertMinutes"] as? Double) ?? 60) * 60)))
            }
            if let n = j["notes"] as? String { r.notes = n }
            try store.save(r, commit: true)
        } else { fail("item is not a \(kind)") }
    } catch { fail(error.localizedDescription) }
    emit(["id": id, "updated": true])

case "delete":
    guard let kind = opt("--kind"), let id = opt("--id") else { fail("delete needs --kind and --id") }
    guard let item = store.calendarItem(withIdentifier: id) else { emit(["id": id, "deleted": false, "reason": "already gone"]) }
    // Mako only ever deletes items in her own calendar or list (this is how undo works).
    guard item.calendar?.title == MAKO_NAME else { fail("refusing to delete an item that Mako didn't create") }
    do {
        if kind == "event", let e = item as? EKEvent { try store.remove(e, span: .thisEvent, commit: true) }
        else if kind == "reminder", let r = item as? EKReminder { try store.remove(r, commit: true) }
        else { fail("item is not a \(kind)") }
    } catch { fail(error.localizedDescription) }
    emit(["id": id, "deleted": true])

case "notify":
    let content = UNMutableNotificationContent()
    content.title = opt("--title") ?? MAKO_NAME
    content.body = opt("--body") ?? ""
    let req = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
    let err: Error? = waitFor { done in UNUserNotificationCenter.current().add(req) { done($0) } }
    if let err = err { fail(err.localizedDescription) }
    emit(["notified": true])

case "run":
    // Launch the planner as our child so it inherits Mako Helper's permissions.
    guard let dash = args.firstIndex(of: "--"), dash + 1 < args.count else { fail("usage: mako-helper run -- <executable> [args...]") }
    let p = Process()
    p.executableURL = URL(fileURLWithPath: args[dash + 1])
    p.arguments = Array(args[(dash + 2)...])
    var env = ProcessInfo.processInfo.environment
    env["MAKO_UNDER_HELPER"] = "1"
    env["MAKO_HELPER_BIN"] = CommandLine.arguments[0]
    p.environment = env
    do { try p.run() } catch { fail("could not start \(args[dash + 1]): \(error.localizedDescription)") }
    p.waitUntilExit()
    exit(p.terminationStatus)

default:
    fail("unknown command: \(cmd)")
}
