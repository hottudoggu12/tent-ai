import loop as L
L.notify("Tent AI test", "Test notification. Tap Approve, Ignore, or Reply to check the buttons. Nothing will change.", {
    "tag": "tentai_test", "importance": "high",
    "actions": [{"action": "TENTAI_APPROVE_test", "title": "Approve"},
                {"action": "TENTAI_IGNORE_test", "title": "Ignore"},
                {"action": "TENTAI_REPLY_test", "title": "Reply", "behavior": "textInput"}]})
print("test sent")
