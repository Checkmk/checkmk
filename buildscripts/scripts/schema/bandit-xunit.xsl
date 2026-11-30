<?xml version="1.0" encoding="UTF-8"?>
<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform"
  xmlns:xs="http://www.w3.org/2001/XMLSchema" exclude-result-prefixes="xs" version="1.0">
  <xsl:output method="xml" indent="yes" encoding="UTF-8"
    cdata-section-elements="system-out system-err failure"/>
  <xsl:decimal-format decimal-separator="." grouping-separator=","/>

  <xsl:template match="testsuite">
    <testsuite>
      <xsl:if test="@name">
        <xsl:attribute name="name">
          <xsl:value-of select="@name"/>
        </xsl:attribute>
      </xsl:if>
      <xsl:if test="@tests">
        <xsl:attribute name="tests">
          <xsl:value-of select="@tests"/>
        </xsl:attribute>
      </xsl:if>
      <xsl:attribute name="errors">
        <xsl:value-of select="count(/testsuite/testcase/error)"/>
      </xsl:attribute>
      <xsl:attribute name="failures">
        <xsl:value-of select="count(/testsuite/testcase/failure)"/>
      </xsl:attribute>
      <xsl:if test="@skips">
        <xsl:attribute name="skipped">
          <xsl:value-of select="@skips"/>
        </xsl:attribute>
      </xsl:if>
      <xsl:if test="@time">
        <xsl:attribute name="time">
          <xsl:value-of select="@time"/>
        </xsl:attribute>
      </xsl:if>

      <xsl:apply-templates select="testcase"/>
    </testsuite>
  </xsl:template>

  <xsl:template match="testcase">
    <testcase>
      <xsl:attribute name="classname">
          <xsl:value-of select="@classname"/>
      </xsl:attribute>
      <xsl:attribute name="name">
        <xsl:value-of select="@name"/>
      </xsl:attribute>
      <xsl:if test="error">
	<xsl:apply-templates/>
      </xsl:if>
      <xsl:if test="failure">
	<xsl:apply-templates/>
      </xsl:if>
    </testcase>
  </xsl:template>

  <!-- remove the 'more_info' attribute from 'error' and 'failure' elements -->
  <xsl:template match="error|failure">
    <xsl:copy>
      <xsl:copy-of select="@*[name() != 'more_info']"/>
      <xsl:apply-templates />
    </xsl:copy>
  </xsl:template>
</xsl:stylesheet>
