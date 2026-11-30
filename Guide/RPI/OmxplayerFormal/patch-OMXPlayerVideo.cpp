$NetBSD$

--- OMXPlayerVideo.cpp.orig
+++ OMXPlayerVideo.cpp
@@ -133,7 +133,9 @@
   m_iCurrentPts       = DVD_NOPTS_VALUE;
   m_frametime         = 0;
   m_bAbort            = false;
-  m_flush             = false;
+  /* m_flush is not cleared here: the decoder thread may still hold a
+     packet from before the Flush() and must discard it.  It is cleared
+     when the next packet is popped from the queue. */
   m_flush_requested   = false;
   m_cached_size       = 0;
   m_iVideoDelay       = 0;
@@ -241,6 +243,8 @@
     }
     else if(!omx_pkt && !m_packets.empty())
     {
+      /* a packet popped after Flush() was queued after it */
+      m_flush = false;
       omx_pkt = m_packets.front();
       m_cached_size -= omx_pkt->size;
       m_packets.pop_front();
