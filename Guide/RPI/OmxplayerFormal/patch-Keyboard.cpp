$NetBSD$

--- Keyboard.cpp.orig
+++ Keyboard.cpp
@@ -13,6 +13,7 @@
 #include "Keyboard.h"
 
 Keyboard::Keyboard() 
+  : m_action(-1), m_eof(false), conn(NULL)
 {
   if (isatty(STDIN_FILENO)) 
   {
@@ -23,7 +24,6 @@
     new_termios = orig_termios;
     new_termios.c_lflag &= ~(ICANON | ECHO | ECHOCTL | ECHONL);
     new_termios.c_cflag |= HUPCL;
-    new_termios.c_cc[VMIN] = 0;
 
     tcsetattr(STDIN_FILENO, TCSANOW, &new_termios);
   } 
@@ -43,8 +43,14 @@
   }
 
   dbus_threads_init_default();
-  Create();
-  m_action = -1;
+}
+
+/* Start the thread only after setKeymap()/setDbusName() have been called,
+   so that m_keymap and m_dbus_name are not modified concurrently. */
+void Keyboard::Start()
+{
+  if (!ThreadHandle())
+    Create();
 }
 
 Keyboard::~Keyboard() 
@@ -74,13 +80,22 @@
   }
 }
 
-void Keyboard::Sleep(unsigned int dwMilliSeconds)
+int Keyboard::Hit()
 {
-  struct timespec req;
-  req.tv_sec = dwMilliSeconds / 1000;
-  req.tv_nsec = (dwMilliSeconds % 1000) * 1000000;
+  struct timeval timeo;
+  fd_set fds;
+
+  timeo.tv_sec = 0;
+  timeo.tv_usec = 200000;
 
-  while ( nanosleep(&req, &req) == -1 && errno == EINTR && (req.tv_nsec > 0 || req.tv_sec > 0));
+  FD_ZERO(&fds);
+  FD_SET(STDIN_FILENO, &fds);
+
+  /* on error (e.g. EINTR) select() leaves fds unmodified */
+  if (select(STDIN_FILENO + 1, &fds, NULL, NULL, &timeo) <= 0)
+    return 0;
+
+  return FD_ISSET(STDIN_FILENO, &fds);
 }
 
 void Keyboard::Process() 
@@ -89,28 +104,52 @@
   {
     if (conn)
       dbus_connection_read_write_dispatch(conn, 0);
-    int ch[8];
-    int chnum = 0;
+    int ch[8] = { 0 };
+    int chnum, nb = 0;
+
+    if (m_eof)
+    {
+      /* stdin reached EOF (e.g. /dev/null, closed pipe, tty hangup):
+         do not spin on a descriptor that is always readable */
+      usleep(200000);
+      continue;
+    }
+
+    if (Hit() == 0)
+      continue;
+
+    if (ioctl(STDIN_FILENO, FIONREAD, &nb) < 0)
+      continue;
+
+    if (nb <= 0)
+    {
+      m_eof = true;
+      continue;
+    }
+
+    for (chnum = 0; chnum < nb && chnum < 8; chnum++) {
+      int c = getchar();
+      if (c == EOF)
+        break;
+      ch[chnum] = c;
+    }
 
-    while ((ch[chnum] = getchar()) != EOF) chnum++;
+    if (chnum == 0)
+      continue;
 
     if (chnum > 1) ch[0] = ch[chnum - 1] | (ch[chnum - 2] << 8);
 
-    if (chnum > 0)
-      CLog::Log(LOGDEBUG, "Keyboard: character %c (0x%x)", ch[0], ch[0]);
+    CLog::Log(LOGDEBUG, "Keyboard: character %c (0x%x)", ch[0], ch[0]);
 
-    if (m_keymap[ch[0]] != 0)
-          send_action(m_keymap[ch[0]]);
-    else
-      Sleep(20);
+    std::map<int,int>::const_iterator it = m_keymap.find(ch[0]);
+    if (it != m_keymap.end() && it->second != 0)
+          send_action(it->second);
   }
 }
 
 int Keyboard::getEvent()
 {
-  int ret = m_action;
-  m_action = -1;
-  return ret;
+  return m_action.exchange(-1);
 }
 
 void Keyboard::send_action(int action) 
