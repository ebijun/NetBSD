$NetBSD$

--- Keyboard.h.orig
+++ Keyboard.h
@@ -4,13 +4,15 @@
 
 #include "OMXThread.h"
 #include <map>
+#include <atomic>
 
  class Keyboard : public OMXThread
  {
  protected:
   struct termios orig_termios;
   int orig_fl;
-  int m_action;
+  std::atomic<int> m_action;
+  bool m_eof;
   DBusConnection *conn;
   std::map<int,int> m_keymap;
   std::string m_dbus_name;
@@ -18,13 +20,14 @@
   Keyboard();
   ~Keyboard();
   void Close();
+  void Start();
+  void restore_term();
   void Process();
   void setKeymap(std::map<int,int> keymap);
   void setDbusName(std::string dbus_name);
-  void Sleep(unsigned int dwMilliSeconds);
+  int Hit();
   int getEvent();
  private:
-  void restore_term();
   void send_action(int action);
   int dbus_connect();
   void dbus_disconnect();
