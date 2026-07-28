package io.ccw100.sandbox.androidsmoke

import android.app.Activity
import android.os.Bundle
import android.view.Gravity
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView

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
        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(48, 48, 48, 48)
            addView(status)
            addView(input)
            addView(button)
        }
        setContentView(content)
    }
}
