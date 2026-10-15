package io.ccw100.sandbox.androidsmoke

import android.app.Activity
import android.os.Bundle
import android.view.Gravity
import android.view.MotionEvent
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import kotlin.math.abs

class MainActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val status = TextView(this).apply {
            text = "Android smoke ready"
            textSize = 24f
            gravity = Gravity.CENTER
        }
        val input = EditText(this).apply {
            hint = "Type here"
            contentDescription = "Smoke input"
        }
        val button = Button(this).apply {
            text = "Tap me"
            setOnClickListener { status.text = "Tap received" }
        }
        var swipeStartY = 0f
        val swipeTarget = TextView(this).apply {
            text = "Swipe here"
            textSize = 20f
            gravity = Gravity.CENTER
            contentDescription = "Swipe target"
            minHeight = 300
            setOnTouchListener { _, event ->
                when (event.actionMasked) {
                    MotionEvent.ACTION_DOWN -> {
                        swipeStartY = event.y
                        true
                    }
                    MotionEvent.ACTION_UP -> {
                        if (abs(event.y - swipeStartY) >= 100f) {
                            status.text = "Swipe received"
                        }
                        true
                    }
                    else -> true
                }
            }
        }
        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(48, 48, 48, 48)
            addView(status)
            addView(input)
            addView(button)
            addView(swipeTarget)
        }
        setContentView(content)
    }
}
